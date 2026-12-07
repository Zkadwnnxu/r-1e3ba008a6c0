import os
import subprocess
import sys
import time
from html.parser import HTMLParser
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen


SOURCE_PAGES = (
    'https://tonkiang.us/iptvproxy.php',
    'https://tonkiang.us/iptvhotelx.php',
)
MAX_DOWNLOAD = 5 * 1024 * 1024
MAX_PROBES = 60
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


def update(output, direct_urls):
    entries = {}
    for index, url in enumerate(direct_urls or SOURCE_PAGES, start=1):
        try:
            found = source_channels(url, discover=not direct_urls)
        except (OSError, ValueError) as error:
            detail = f' (HTTP {error.code})' if isinstance(error, HTTPError) else ''
            print(f'Source {index}: unable to fetch a playlist{detail}', file=sys.stderr)
            continue
        if not found:
            print(f'Source {index}: no channel entries in the response', file=sys.stderr)
        for stream_url, info in found:
            entries.setdefault(stream_url, info)

    if not entries:
        raise RuntimeError('No channel entries were found. Check the source or configure a direct subscription.')

    playable = {}
    for index, (url, info) in enumerate(islice(entries.items(), MAX_PROBES)):
        if index:
            time.sleep(0.3)
        if is_playable(url):
            playable[url] = info
    print(f'Checked {min(len(entries), MAX_PROBES)} of {len(entries)} unique streams')
    if not playable:
        raise RuntimeError('No playable channels passed the FFmpeg checks.')

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False, mode='w', encoding='utf-8', newline='\n') as temp:
        temp_path = Path(temp.name)
        try:
            temp.write('#EXTM3U\n')
            for url, info in playable.items():
                temp.write(f'{info}\n{url}\n')
            temp.close()
            temp_path.replace(output)
        finally:
            temp.close()
            temp_path.unlink(missing_ok=True)
    return len(playable)


if __name__ == '__main__':
    direct_urls = tuple(os.environ.pop('IPTV_SOURCE_URLS', '').split())
    try:
        count = update(Path('data/private-export/tonkiang.m3u'), direct_urls)
    except (RuntimeError, OSError) as error:
        print(error if isinstance(error, RuntimeError) else 'Unable to write playlist', file=sys.stderr)
        sys.exit(1)
    print(f'Wrote {count} channel entries')
