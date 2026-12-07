import tempfile
import unittest
from subprocess import CompletedProcess, TimeoutExpired
from pathlib import Path
from unittest.mock import patch

import fetch_iptv


class FetchIPTVTest(unittest.TestCase):
    def test_worldwide_keeps_country_groups_and_unsampled_entries(self):
        primary, secondary = 'https://example.com/global', 'https://example.com/extra'
        documents = {
            primary: (primary, '#EXTM3U\n'
                      '#EXTINF:-1 group-title="France",France\nhttps://example.com/one\n'
                      '#EXTINF:-1 group-title="Canada",Canada\nhttps://example.com/one\n'
                      '#EXTINF:-1 group-title="Japan",Japan\nhttps://example.com/two\n'),
            secondary: (secondary, '#EXTM3U\n'
                        '#EXTINF:-1,Duplicate\nhttps://example.com/one\n'
                        '#EXTINF:-1,Extra\nhttps://example.com/three\n'
                        '#EXTINF:-1,Private\nhttp://192.168.1.1/private\n'
                        '#EXTINF:-1,Credential\nhttps://example.com/four?token=abc\n'),
        }

        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch_iptv, 'download', documents.__getitem__), \
                patch.object(fetch_iptv, 'is_playable', return_value=False) as probe:
            output = Path(tmp) / 'playlist.m3u'
            self.assertEqual(fetch_iptv.update(output, (primary, secondary), worldwide=True), 4)
            self.assertEqual(probe.call_count, 3)
            text = output.read_text(encoding='utf-8')
            self.assertIn('group-title="France"', text)
            self.assertIn('group-title="Canada"', text)
            self.assertIn('group-title="Japan"', text)
            self.assertIn('Extra\nhttps://example.com/three', text)
            self.assertNotIn('Duplicate', text)
            self.assertNotIn('192.168.1.1', text)
            self.assertNotIn('token=', text)

    def test_ffmpeg_errors_and_timeouts_fail_the_probe(self):
        url = 'https://example.com/live.m3u8'
        results = [CompletedProcess([], 0), CompletedProcess([], 1), TimeoutExpired([], 8)]
        with patch.object(fetch_iptv.subprocess, 'run', side_effect=results) as run:
            self.assertTrue(fetch_iptv.is_playable(url))
            self.assertFalse(fetch_iptv.is_playable(url))
            self.assertFalse(fetch_iptv.is_playable(url))
            self.assertIn('empty_output', run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs['timeout'], 8)

    def test_merges_public_exports_and_resolves_relative_addresses(self):
        proxy, hotel = fetch_iptv.SOURCE_PAGES
        export = 'https://tonkiang.us/lists/proxy.m3u8?format=list'
        documents = {
            proxy: (proxy, "<a href='/lists/proxy.m3u8?format=list'>M3U</a>"),
            export: (export, '\ufeff#EXTM3U\n#EXTINF:-1 group-title="News, World",News\n../live.m3u8\n'),
            hotel: (hotel, '#EXTM3U\n#EXTINF:-1,Duplicate\n/live.m3u8\n#EXTINF:-1,体育\n/sport.m3u8\n'),
        }

        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch_iptv, 'download', documents.__getitem__), \
                patch.object(fetch_iptv, 'is_playable', return_value=True) as probe:
            output = Path(tmp) / 'playlist.m3u'
            self.assertEqual(fetch_iptv.update(output, ()), 2)
            self.assertEqual([call.args[0] for call in probe.call_args_list], [
                'https://tonkiang.us/live.m3u8', 'https://tonkiang.us/sport.m3u8',
            ])
            self.assertEqual(output.read_text(encoding='utf-8'), (
                '#EXTM3U\n#EXTINF:-1 group-title="News, World",News\n'
                'https://tonkiang.us/live.m3u8\n#EXTINF:-1,体育\nhttps://tonkiang.us/sport.m3u8\n'
            ))

    def test_challenge_and_hls_media_do_not_replace_existing_playlist(self):
        proxy, hotel = fetch_iptv.SOURCE_PAGES
        documents = {
            proxy: ('https://tonkiang.us/verify.html', '<h1>Not a Robot?</h1>'),
            hotel: (hotel, '#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nsegment.ts\n'),
        }

        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch_iptv, 'download', documents.__getitem__):
            output = Path(tmp) / 'playlist.m3u'
            output.write_text('previous', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'No channel entries'):
                fetch_iptv.update(output, ())
            self.assertEqual(output.read_text(encoding='utf-8'), 'previous')

    def test_direct_playlist_overrides_source_pages(self):
        url = 'https://example.com/export'
        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch_iptv, 'download') as download, \
                patch.object(fetch_iptv, 'is_playable', return_value=True):
            download.return_value = url, '#EXTM3U\n#EXTINF:-1,News\nhttps://example.com/live.m3u8\n'
            self.assertEqual(fetch_iptv.update(Path(tmp) / 'playlist.m3u', (url,)), 1)
            download.assert_called_once_with(url)

    def test_all_failed_probes_leave_existing_file_untouched(self):
        url = 'https://example.com/export'
        with tempfile.TemporaryDirectory() as tmp, patch.object(fetch_iptv, 'download') as download, \
                patch.object(fetch_iptv, 'is_playable', return_value=False):
            download.return_value = url, '#EXTM3U\n#EXTINF:-1,News\nhttps://example.com/live.m3u8\n'
            output = Path(tmp) / 'playlist.m3u'
            output.write_text('previous', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'No playable channels'):
                fetch_iptv.update(output, (url,))
            self.assertEqual(output.read_text(encoding='utf-8'), 'previous')


if __name__ == '__main__':
    unittest.main()
