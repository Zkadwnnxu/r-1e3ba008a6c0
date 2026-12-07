import argparse
import ipaddress
import os
import re
import subprocess
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen


SOURCE_PAGES = (
    'https://tonkiang.us/iptvproxy.php',
    'https://tonkiang.us/iptvhotelx.php',
)
WORLDWIDE_SOURCES = (
    'https://iptv-org.github.io/iptv/index.country.m3u',
    'https://m3u.ibert.me/o_all.m3u',
    'https://m3u.ibert.me/all.m3u',
    'https://cdn.jsdelivr.net/gh/Guovin/iptv-api@gd/output/result.m3u',
    'https://raw.githubusercontent.com/vbskycn/iptv/refs/heads/master/tv/iptv4.m3u',
)
COUNTRY_GROUP = re.compile(r'\bgroup-title="([^"]*)"')
SENSITIVE_QUERY = re.compile(r'(?:^|&)(?:access_token|auth|jwt|key|password|secret|signature|token)=', re.I)
MAX_DOWNLOAD = 5 * 1024 * 1024
MAX_PROBES = 60
WORLDWIDE_PROBES = 12
PROBE_TIMEOUT = 8


class PlaylistLinks(HTMLParser):
    def __init__(self, page_url):
        super().__init__()
        self.page_url = page_url
        self.urls = dict()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get('href')
        if tag != 'a' or not href:
            return
        url = urljoin(self.page_url, href)
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.netloc == urlsplit(self.page_url).netloc
                and parts.path.lower().endswith(('.m3u', '.m3u8'))):
            self.urls[url] = None


def download(url):
    if urlsplit(url).scheme != 'https':
        raise ValueError('Expected an HTTPS playlist URL')
    with urlopen(url, timeout=20) as response:
        body = response.read(MAX_DOWNLOAD + 1)
        if len(body) > MAX_DOWNLOAD:
            raise ValueError('Playlist response exceeds the size limit')
        return response.url, body.decode('utf-8-sig', errors='replace')


def channels(document, base_url):
    lines = [line.strip() for line in document.splitlines() if line.strip()]
    if not lines or lines[0].lstrip('\ufeff').split(maxsplit=1)[:1] != ['#EXTM3U']:
        return
    if any(line.startswith('#EXT-X-') for line in lines):
        return

    info = None
    for line in lines[1:]:
        if line.startswith('#EXTINF:'):
            info = line if ',' in line else None
        elif not line.startswith('#'):
            url = urljoin(base_url, line)
            parts = urlsplit(url)
            if info and parts.scheme in ('http', 'https') and parts.hostname:
                yield url, info
            info = None


def source_channels(url, discover):
    page_url, document = download(url)
    if 'verify.html' in urlsplit(page_url).path.lower() or 'not a robot' in document.lower():
        raise ValueError('Site requires human verification')
    entries = list(channels(document, page_url))
    if entries or not discover:
        return entries

    links = PlaylistLinks(page_url)
    links.feed(document)
    if links.urls:
        export_url, body = download(next(iter(links.urls)))
        return list(channels(body, export_url))
    return []


def is_playable(url):
    command = [
        'ffmpeg', '-nostdin', '-v', 'error', '-abort_on', 'empty_output',
        '-protocol_whitelist', 'http,https,tcp,tls,crypto', '-rw_timeout', '5000000',
        '-i', url, '-map', '0:V:0', '-frames:v', '1', '-f', 'null', '-',
    ]
    try:
        result = subprocess.run(command, capture_output=True, timeout=PROBE_TIMEOUT)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False
    except FileNotFoundError:
        raise RuntimeError('FFmpeg is required to check channel playback') from None


def public_stream(url):
    parts = urlsplit(url)
    host = parts.hostname
    if not host or parts.username or parts.password or SENSITIVE_QUERY.search(parts.query):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return '.' in host and not host.endswith(('.local', '.localhost', '.internal'))


def update(output, direct_urls, *, worldwide=False):
    entries = {}
    seen_urls = set()
    sources = direct_urls or (WORLDWIDE_SOURCES if worldwide else SOURCE_PAGES)
    for index, url in enumerate(sources, start=1):
        try:
            found = source_channels(url, discover=not direct_urls and not worldwide)
        except (OSError, ValueError) as error:
            detail = f' (HTTP {error.code})' if isinstance(error, HTTPError) else ''
            print(f'Source {index}: unable to fetch a playlist{detail}', file=sys.stderr)
            continue
        if not found:
            print(f'Source {index}: no channel entries in the response', file=sys.stderr)
        elif worldwide:
            print(f'Source {index}: found {len(found)} entries')
        for stream_url, info in found:
            if worldwide and not public_stream(stream_url):
                continue
            if stream_url in seen_urls and (not worldwide or index != 1):
                continue
            group = COUNTRY_GROUP.search(info) if worldwide and index == 1 else None
            entries.setdefault((stream_url, group[1] if group else ''), info)
            seen_urls.add(stream_url)

    if not entries:
        raise RuntimeError('No channel entries were found. Check the source or configure a direct subscription.')

    unique_urls = list(dict.fromkeys(url for url, _ in entries))
    if worldwide:
        count = min(len(unique_urls), WORLDWIDE_PROBES)
        sample = [unique_urls[index * len(unique_urls) // count] for index in range(count)]
    else:
        sample = unique_urls[:MAX_PROBES]
    playable = set()
    for index, url in enumerate(sample):
        if index:
            time.sleep(0.3)
        if is_playable(url):
            playable.add(url)
    print(f'Decoded {len(playable)} of {len(sample)} sampled streams ({len(unique_urls)} unique addresses)')
    if not worldwide and not playable:
        raise RuntimeError('No playable channels passed the FFmpeg checks.')
    playlist = [(url, info) for (url, _), info in entries.items() if worldwide or url in playable]

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False, mode='w', encoding='utf-8', newline='\n') as temp:
        temp_path = Path(temp.name)
        try:
            temp.write('#EXTM3U\n')
            if worldwide:
                temp.write('# FFmpeg checked a sample. Playback is not verified for every entry.\n')
                if not direct_urls:
                    for source in WORLDWIDE_SOURCES:
                        temp.write(f'# Source: {source}\n')
            for url, info in playlist:
                temp.write(f'{info}\n{url}\n')
            temp.close()
            temp_path.replace(output)
        finally:
            temp.close()
            temp_path.unlink(missing_ok=True)
    return len(playlist)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Fetch and check IPTV playlists')
    parser.add_argument('--worldwide', action='store_true', help='keep the complete global playlist and sample playback')
    parser.add_argument('--output', type=Path, default=Path('data/private-export/tonkiang.m3u'))
    args = parser.parse_args()
    direct_urls = tuple(os.environ.pop('IPTV_SOURCE_URLS', '').split())
    try:
        count = update(args.output, direct_urls, worldwide=args.worldwide)
    except (RuntimeError, OSError) as error:
        print(error if isinstance(error, RuntimeError) else 'Unable to write playlist', file=sys.stderr)
        sys.exit(1)
    print(f'Wrote {count} channel entries')
