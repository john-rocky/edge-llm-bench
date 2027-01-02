"""Offline checks for fetch.py."""
import contextlib
import io
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from hashlib import sha256
from http.client import IncompleteRead
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import DEFAULT, patch
from urllib.error import HTTPError
from urllib.request import HTTPSHandler

if __package__:
    from . import fetch
else:
    import fetch

URL = 'https://example.org/a.bin'
SOURCE = 'hf:example/model/a.bin'
RESOLVE = fetch.HUB + '/example/model/resolve/main/'
DATA = b'abcdef'
MARK = 'sha256:' + sha256(DATA).hexdigest()


class Reply(io.BytesIO):
    def __init__(self, data=DATA, status=200, error=None, **headers):
        super().__init__(data)
        self.code = self.status = status
        self.msg = 'reply'
        self.headers = Message()
        self.error = error
        for key, value in {'Content_Length': len(data), **headers}.items():
            self.headers[key.replace('_', '-')] = str(value)

    def info(self):
        return self.headers

    def read(self, *args):
        if self.error and self.tell() == len(self.getvalue()):
            raise self.error
        return super().read(*args)


class FetchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()      # a Mac keeps temporary files behind a link
        self.target = self.root / 'a.bin'
        self.cache = self.root / 'cache'
        self.home = self.root / 'home'
        self.home.mkdir()
        self.env = patch.dict(os.environ, BENCH_CACHE=str(self.cache), HF_HOME=str(self.home),
                              HF_TOKEN='', NO_PROXY='*')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.log = io.StringIO()
        stderr = redirect_stderr(self.log)
        stderr.__enter__()
        self.addCleanup(stderr.__exit__, None, None, None)
        self.notes, self.calls, self.answers = [], [], []
        transport = patch.object(HTTPSHandler, 'https_open', self.answer)
        transport.start()
        self.addCleanup(transport.stop)
        locks = patch.object(sys.modules[fetch.hold_all.__module__], 'LOCKS', self.root / 'locks')      # who measures on this computer has no say here
        locks.start()
        self.addCleanup(locks.stop)
        disk = patch.object(fetch.shutil, 'disk_usage', return_value=SimpleNamespace(free=10**11))
        self.disk = disk.start()
        self.addCleanup(disk.stop)

    def answer(self, request):
        self.calls.append((request.full_url, request.get_header('Range'), request.get_header('Authorization')))
        self.assertTrue(self.answers, f'Unexpected request to {request.full_url}')
        reply = self.answers.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply() if callable(reply) else reply

    def get(self, source=SOURCE, **fields):
        return fetch.fetch({'from': source, **fields}, self.notes.append)['file']

    def test_a_command_ends_its_line(self):
        """Whoever pastes what a message gives gets no full stop with it."""
        for path in Path(fetch.__file__).parent.glob("*.py"):
            if not path.name.startswith("test_"):
                for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    self.assertNotRegex(line, r"python3 next/\w+\.py [^\"']*(clean|\}|\w)\.[\"']", f"{path.name}:{n}")

    def test_empty_list(self):
        text = self.cli('list')
        self.assertIn(str(self.cache), text)
        self.assertIn('empty', text.lower())
        self.assertFalse(self.cache.exists())

    def test_clean_preview(self):
        self.answers = [Reply(), Reply()]
        self.cli('one')
        old, recent = self.get().parent, self.get(URL).parent
        os.utime(old, (10, 10))
        def stamps():
            return {p: fetch._stamp(p) for p in self.root.rglob('*')}
        before = stamps()
        text = self.cli('clean', '--keep-gb', '6e-9', '--dry-run')
        self.assertEqual(before, stamps())
        self.assertRegex(text, r'(?im)^one .*would remove.*' + old.name)
        self.assertNotRegex(text, r'(?im)would remove.*' + recent.name)
        self.assertIn('Total', text)
        self.assertIn('MB', text)

    def test_cache_units(self):
        self.answers = [Reply()]
        path = self.get()
        with path.open('r+b') as out:
            out.truncate(200_000_000)
        fetch._remember(path, fetch._stamp(path))
        text = self.cli('list')
        self.assertRegex(text, r'^one .*0\.2 GB')
        self.assertRegex(text, r'Total.*0\.2 GB')

    def test_cache_help(self):
        with redirect_stdout(io.StringIO()) as out, patch.object(sys, 'argv', ['fetch.py', '--help']), self.assertRaises(SystemExit):
            fetch.main()
        for word in ('list', 'clean', 'ID'):
            self.assertIn('fetch.py ' + word, out.getvalue())
        self.assertIn('--dry-run', out.getvalue())

    def test_local_and_with(self):
        self.target.write_bytes(DATA)
        folder = self.root / 'draft'
        folder.mkdir()
        entry = {'from': str(self.target), 'with': {'draft': str(folder)}}
        self.assertEqual(fetch.fetch(entry, self.notes.append), {'file': self.target, 'draft': folder})
        self.assertIn(MARK, self.notes[0])
        with self.assertRaisesRegex(ValueError, 'expected sha256:bad'):
            self.get(str(self.target), mark='sha256:bad')
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertFalse((self.cache / 'files').exists())

    def test_genai_download(self):
        import find_files
        from test_find_files import Hub, REPO, genai
        from scripts.test_model_bits_onnx import Model, TINY
        model = Model({"gate": 8, "o": 8}, outside=True)
        files = {"genai_config.json": genai("cuda"), "config.json": json.dumps(TINY).encode(),
                 "model.onnx": model.bytes().replace(b"model.onnx.data", b"weights-001.bin"),
                 "weights-001.bin": bytes(model.data), "tokenizer.json": b"{}"}
        tree = dict(files, **{"README.md": b"text", "other.onnx": b"x", "model.onnx.data": b"unused"})
        hub = Hub()
        hub.add(REPO, tree)
        row, _ = find_files.describe("hf:" + REPO, hub)
        def answer(url, info=None, **kw):
            if "/tree/" in url:
                info["link"] = ""
                return json.dumps([dict(path=n, size=len(d), type="file") for n, d in tree.items()])
            return hub(url, **kw)
        with patch.object(fetch, "look", answer):
            down = fetch._downloads(row, self.home, "", {})
        self.assertEqual({self.home / n for n in files}, set(down))
        for path in down:
            path.write_bytes(files[path.name])
        self.assertEqual(row["mark"], fetch.mark_of(self.home))

    def test_folder_mark(self):
        root = self.root / 'files'
        def write(*names):
            for name in names:
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                (root / name).write_bytes(name.encode())

        from scripts import answer_check
        write('main.mlirb', 'a/z', 'é')
        self.assertEqual(fetch.mark_of(root), 'sha256:' + answer_check.content_key(root, 'onnxruntime-genai'))
        write('test.aimodel/main.mlirb')
        (root / 'metadata.json').write_text('{"assets":{"main":"test.aimodel"}}')
        self.assertEqual(answer_check.graph_key(root), sha256(b'test.aimodel/main.mlirb').hexdigest())
        (root / 'metadata.json').unlink()
        write('model.safetensors', 'config.json', 'tokenizer.json', 'README.md')
        whole = fetch.mark_of(root)
        self.assertEqual(whole, 'sha256:' + answer_check.content_key(root))
        (root / 'README.md').write_bytes(b'other')
        self.assertEqual(fetch.mark_of(root), whole)
        (root / 'config.json').write_bytes(b'other settings')
        self.assertNotEqual(fetch.mark_of(root), whole)

    def test_a_name_with_a_space(self):
        """The command that a message gives works as it stands."""
        path = self.root / 'my file.bin'
        path.write_bytes(DATA)
        with self.assertRaises(ValueError) as error:
            self.get(str(path), mark='sha256:' + '0' * 64)
        self.assertIn('next/add.py file ' + fetch.join([str(path)]), str(error.exception))
        self.assertNotIn(f'file {path}', str(error.exception))
        gone = {'id': 'my file', 'from': str(self.root / 'gone.bin')}
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'next/fetch.py ' + re.escape(fetch.join(['my file'])) + '$'):
            fetch.smallest([gone], SimpleNamespace(where=lambda name, key: 'files.jsonl:1'))
        class Lists(dict):
            where = staticmethod(lambda name, key: 'files.jsonl:1')
        with patch.dict(sys.modules, read_lists=SimpleNamespace(read=lambda: Lists(files={'my file': gone}))), \
                patch.object(sys, 'argv', ['fetch.py', 'my file']), self.assertRaises(SystemExit) as end:
            fetch.main()
        self.assertTrue(str(end.exception.code).endswith('next/fetch.py ' + fetch.join(['my file'])), end.exception.code)

    def test_split_file(self):
        from scripts import model_bits
        shas = {f'x-0000{i}-of-00002.gguf': sha256(data).hexdigest() for i, data in ((1, b'one'), (2, b'two'))}
        entry = {'from': 'https://example.org/x-00001-of-00002.gguf', 'mark': 'sha256:' + model_bits.content_key(shas), 'bytes': 4}
        self.answers = [Reply(b'one'), Reply(b'two')]
        path = fetch.fetch(entry)['file']
        self.assertEqual([path.name, path.with_name('x-00002-of-00002.gguf').read_bytes()], ['x-00001-of-00002.gguf', b'two'])
        with self.assertRaisesRegex(ValueError, 'move all 2 parts away'):
            fetch._check(path, MARK, 'sha256:0')
        self.assertEqual([c[0].rsplit('/')[-1] for c in self.calls], sorted(shas))
        path.with_name('x-00002-of-00002.gguf').write_bytes(b'TWO')
        with self.assertRaisesRegex(ValueError, 'expected ' + entry['mark']):
            fetch.fetch(entry)

    def test_split_file_mark(self):
        from scripts import answer_check
        for part in (1, 2):
            (self.root / f'x-0000{part}-of-00002.gguf').write_bytes(bytes([part]))
        first = self.root / 'x-00001-of-00002.gguf'
        self.assertEqual(fetch.mark_of(first), 'sha256:' + answer_check.content_key(first))
        (self.root / 'x-00002-of-00002.gguf').unlink()
        with self.assertRaisesRegex(ValueError, 'shards missing: x-00002-of-00002.gguf'):
            fetch.mark_of(first)

    def test_range_json_and_retries(self):
        self.answers = [TimeoutError(), ConnectionResetError(), Reply(b'bc', 206, Content_Range='bytes 1-2/6'),
                        Reply(b'{"a":1}')]
        with patch.object(fetch.time, 'sleep'):
            self.assertEqual(fetch.look(URL, 1, 2), b'bc')
        self.assertEqual(self.calls, [(URL, 'bytes=1-2', None)] * 3)
        self.assertEqual(fetch.page(URL), {'a': 1})
        self.answers = [TimeoutError()] * 3
        with patch.object(fetch.time, 'sleep'), self.assertRaisesRegex(ValueError, 'network.*retry'):
            fetch.look(URL)
        self.assertEqual(len(self.calls), 7)

    def test_redirect(self):
        os.environ['HF_TOKEN'] = 'private'
        self.answers = [Reply(b'', 302, Location=URL, X_Repo_Commit='abc123'), Reply()]
        self.assertEqual(self.get().read_bytes(), DATA)
        self.assertEqual(self.calls, [(RESOLVE + 'a.bin', None, 'Bearer private'), (URL, None, None)])
        self.assertIn('revision abc123', ' '.join(self.notes))
        self.notes.clear()
        self.get()
        self.assertIn('revision abc123', ' '.join(self.notes))
        self.assertNotIn('private', self.log.getvalue() + str(self.notes))

    def test_https_only(self):
        with self.assertRaisesRegex(ValueError, 'HTTPS'):
            fetch.look('http://example.org')
        self.answers = [Reply(b'', 302, Location='http://example.org')]
        with self.assertRaisesRegex(ValueError, 'HTTPS'):
            fetch.look(URL)

    def test_gated(self):
        (self.home / 'token').write_text('private\n', encoding='utf-8')
        self.answers = [Reply(b'', 403)]
        with self.assertRaisesRegex(ValueError, 'Ask for access at https://huggingface.co/example/model') as caught:
            self.get()
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.calls[0][2], 'Bearer private')

    def test_snapshot(self):
        hub = self.home / 'hub/models--example--model'
        path = hub / 'snapshots/abc/a.bin'
        path.parent.mkdir(parents=True)
        path.write_bytes(DATA)
        (hub / 'refs').mkdir()
        (hub / 'refs/main').write_text('abc', encoding='utf-8')
        self.assertEqual(self.get(revision='abc', bytes=6, mark=MARK), path)
        self.assertEqual(self.get(), path)
        with self.assertRaisesRegex(ValueError, 'wrong size'):
            self.get(bytes=9)
        self.assertFalse(self.calls)
        # Another content is wanted: the copy there stays as it is, and the server is asked.
        self.answers = [Reply()]
        with self.assertRaisesRegex(ValueError, 'expected sha256:bad'):
            self.get(mark='sha256:bad')
        self.assertEqual(path.read_bytes(), DATA)

    def test_both_marks_of_an_mlx_snapshot(self):
        path = self.home / 'hub/models--example--model/snapshots/main'
        path.mkdir(parents=True)
        names = ('model.safetensors', 'config.json', 'metadata.json')
        for name in names:
            (path / name).write_bytes(DATA)
        for files in (names, names[:2]):
            mark = 'sha256:' + fetch.model_bits.content_key(dict.fromkeys(files, MARK[7:]))
            self.assertEqual(self.get('hf:example/model/', mark=mark), path)
            # What a run writes beside its numbers is the mark that it was asked for.
            self.assertEqual(fetch.describe('hf:example/model/', path, dict({'from': 'hf:example/model/'}, mark=mark))['mark'], mark)
        self.assertFalse(self.calls)

    def test_half_a_snapshot(self):
        """Another program fetched only the settings of a model. The whole folder is fetched beside it."""
        path = self.home / 'hub/models--example--model/snapshots/main/config.json'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{}')
        files = [{'type': 'file', 'path': n, 'size': 6} for n in ('a.bin', 'b.bin')]
        self.answers = [Reply(json.dumps(files).encode(), X_Repo_Commit='abc'), Reply(), Reply()]
        folder = self.get('hf:example/model/', mark=self.mark_of_tree())
        self.assertIn(self.cache / 'files', folder.parents)
        self.assertEqual([path], [p for p in self.home.rglob('*') if p.is_file()])

    def mark_of_tree(self):
        whole = self.root / 'whole'
        whole.mkdir()
        for name in ('a.bin', 'b.bin'):
            (whole / name).write_bytes(DATA)
        return fetch.mark_of(whole)

    def test_two_contents_of_one_address(self):
        """What "main" was last month and what it is today: each has its place, and the first is not thrown out for the second."""
        other = b'sixsix'
        mark = 'sha256:' + sha256(other).hexdigest()
        self.answers = [Reply(), Reply(other)]
        first, second = self.get(mark=MARK), self.get(mark=mark)
        self.assertNotEqual(first, second)
        self.assertEqual((DATA, other), (first.read_bytes(), second.read_bytes()))
        self.assertEqual((first, second), (self.get(mark=MARK), self.get(mark=mark)))
        self.assertEqual((first, second), tuple(fetch.available(SOURCE, mark=m) for m in (MARK, mark)))
        self.assertIsNone(fetch.available(SOURCE))

    def test_provisional_mark(self):
        self.answers = [Reply(), Reply()]
        self.get(mark='name:example/model/a.bin')
        self.get(revision='abc', mark='rev:example/model@abc')
        self.get(revision='abc', mark='rev:example/model@abc/a.bin')
        self.assertEqual(sum(MARK in note for note in self.notes), 3)
        with self.assertRaisesRegex(ValueError, 'expected rev:example/model@wrong'):
            self.get(revision='abc', mark='rev:example/model@wrong')

    def test_every_mark_of_the_lists(self):
        """A mark without a digest says where the file is, so whatever lies there is right. A digest says what it must be."""
        lines = (Path(fetch.__file__).parent / 'lists/files.jsonl').read_text(encoding='utf-8').splitlines()
        rows = [json.loads(line) for line in lines if line.startswith('{')]
        loose = [row['id'] for row in rows if not row.get('mark', '').startswith('sha256:')]
        self.assertTrue(loose)
        for row in rows:
            with self.subTest(row['id']):
                self.assertEqual(None if row['id'] in loose else row['mark'], fetch.pin(row))
        for place, mark in itertools.product(('hf:example/model', 'hf:example/model/'), ('name:example/model', 'name:example/model/', 'rev:example/model@abc')):
            self.assertIsNone(fetch.pin({'from': place, 'mark': mark, 'revision': 'abc'}))
        self.assertEqual('name:example/other', fetch.pin({'from': SOURCE, 'mark': 'name:example/other'}))
        self.assertEqual('rev:example/model@old', fetch.pin({'from': SOURCE, 'mark': 'rev:example/model@old', 'revision': 'new'}))

    def test_content_of(self):
        """A plan can say which content it means when a copy lies here already. Nobody is asked for it."""
        named = {'from': SOURCE, 'mark': 'name:example/model/a.bin'}
        self.assertEqual(named['mark'], fetch.content_of(named))
        self.answers = [Reply()]
        path = self.get(mark=named['mark'])
        self.calls.clear()
        self.assertEqual(MARK, fetch.content_of(named))
        # From now on the content is wanted by its digest. The copy that lies there is taken, not fetched a second time.
        self.assertEqual((path, path), (self.get(mark=MARK), fetch.available(SOURCE, mark=MARK)))
        self.assertFalse(self.calls)
        path.write_bytes(b'sixsix')
        self.assertIsNone(fetch.available(SOURCE, mark=MARK))
        self.answers = [Reply()]
        self.assertNotEqual(path, self.get(mark=MARK))
        self.assertEqual(b'sixsix', path.read_bytes())

    def test_content_of_half_a_folder(self):
        """Half a folder has another digest than the whole one."""
        files = [{'type': 'file', 'path': n, 'size': 6} for n in ('a.bin', 'b.bin')]
        def listing():
            return Reply(json.dumps(files).encode(), X_Repo_Commit='abc')
        named = {'from': 'hf:example/model/', 'mark': 'name:example/model'}
        with patch.object(fetch, 'ThreadPoolExecutor', side_effect=lambda n: ThreadPoolExecutor(1)):
            self.answers = [listing(), Reply(), *[Reply(error=OSError('gone'), data=b'')] * 3]
            with self.assertRaises(ValueError):
                self.get(named['from'], mark=named['mark'])
            self.assertEqual(named['mark'], fetch.content_of(named))
            self.answers = [listing(), Reply()]
            folder = self.get(named['from'], mark=named['mark'])
        mark = self.mark_of_tree()
        self.assertEqual(mark, fetch.content_of(named))
        self.calls.clear()
        self.assertEqual(folder, self.get(named['from'], mark=mark))
        self.assertFalse(self.calls)

    def test_direct_snapshot(self):
        path = self.home / 'models--example--model/snapshots/main/a.bin'
        path.parent.mkdir(parents=True)
        path.write_bytes(DATA)
        self.assertEqual(self.get(bytes=6), path)

    def test_address_and_revision(self):
        self.answers = [Reply(), Reply(), Reply()]
        a = self.get(revision='abc')
        b = self.get(revision='def')
        c = self.get(URL + '?id=1')
        self.assertEqual(self.get(revision='abc'), a)
        self.assertEqual(self.calls[0][0], RESOLVE.replace('main', 'abc') + 'a.bin')
        self.assertEqual(len({a, b, c}), 3)
        self.assertIn('abc', str(a))
        self.assertIn('example', str(a))
        for path in (a, b, c):
            self.assertIn(self.cache / 'files', path.parents)
            self.assertEqual(path.name, 'a.bin')

    def tree(self, sub):
        url = fetch.HUB + '/api/models/example/model/tree/main/' + sub.rstrip('/') + '?recursive=true'
        def item(name):
            return {'type': 'file', 'path': sub + name, 'size': 6}
        first = [item('a.bin'), item('a.PNG'), item('notes.md'), dict(item('sub'), type='directory')]
        self.answers = [Reply(json.dumps(first).encode(), Link='<?page=2>; rel="next"', X_Repo_Commit='abc'),
                        Reply(json.dumps([item('sub/b')]).encode()), Reply(), Reply()]
        with patch.object(fetch, 'ThreadPoolExecutor', side_effect=lambda n: ThreadPoolExecutor(1)) as workers:
            root = self.get('hf:example/model/' + sub, bytes=12)
        workers.assert_called_once_with(4)
        self.assertEqual(self.calls[0][0], url)
        self.assertEqual(self.calls[1][0], url.split('?')[0] + '?page=2')
        self.assertEqual([x[0] for x in self.calls[2:]], [RESOLVE + sub + n for n in ('a.bin', 'sub/b')])
        self.assertEqual((root / 'sub/b').read_bytes(), DATA)
        self.assertEqual((root / 'a.bin').read_bytes(), DATA)
        self.assertIn('revision abc', ' '.join(self.notes))

    def test_subfolder(self):
        self.tree('weights/')

    def test_whole_repository(self):
        self.tree('')

    def test_tree_escape(self):
        self.answers = [Reply(b'[{"path":"../outside","type":"file"}]')]
        with self.assertRaisesRegex(ValueError, 'Unsafe tree path'):
            self.get('hf:example/model/')

    def test_space_to_keep_free(self):
        with patch.object(fetch.shutil, 'disk_usage', return_value=SimpleNamespace(free=70*10**9)):
            fetch._room(Path('x'), 6*10**9)
            with patch.dict(os.environ, BENCH_KEEP_FREE='68.5'):
                fetch._room(Path('x'), 10**9)
                with self.assertRaisesRegex(ValueError, 'plus 68.5 GB'): fetch._room(Path('x'), 6*10**9)

    def test_free_and_progress(self):
        self.disk.return_value.free = 5_000_000_005
        with self.assertRaisesRegex(ValueError, '6 bytes plus 5 GB, 5000000005 bytes free'):
            self.get(bytes=6)
        self.assertFalse(self.calls)
        self.disk.return_value.free += 1
        self.answers = [Reply(), Reply()]
        self.get(bytes=6)
        self.assertEqual(self.log.getvalue().splitlines(), ['a.bin 6 bytes'])
        with patch.object(self.log, 'isatty', return_value=True), patch.object(fetch, 'BLOCK', 2):
            self.get(URL)
        self.assertIn('\ra.bin 2 bytes\ra.bin 4 bytes', self.log.getvalue())

    def test_unknown_size(self):
        self.disk.return_value.free = 5_000_000_001
        self.answers = [Reply()]
        with self.assertRaisesRegex(ValueError, '6 bytes plus 5 GB'):
            self.get()

    def test_other(self):
        """A digest mismatch leaves the downloaded file in place. Subsequent runs report the same error without downloading it again."""
        wrong = 'sha256:' + '0' * 64
        self.answers = [Reply()]
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, MARK + ', expected ' + wrong + r'.*files\.jsonl.*move it away'):
                self.get(mark=wrong)
        path, = self.cache.glob('files/*/a.bin*')
        self.assertEqual((1, 'a.bin', DATA), (len(self.calls), path.name, path.read_bytes()))
        path.unlink()
        self.answers = [Reply()]
        with self.assertRaisesRegex(ValueError, 'expected'):
            self.get(mark=wrong)

    def test_changed_after_it_came(self):
        """A copy that somebody changed is named, whichever part of the model it is. It stays, and nothing is fetched beside it."""
        split = 'https://example.org/x-00001-of-00002.gguf'
        self.answers = [Reply(), Reply(), Reply()]
        first, single = self.get(split), self.get()
        for path, source in ((first, split), (first.with_name('x-00002-of-00002.gguf'), split), (single, SOURCE)):
            with self.subTest(path.name):
                path.write_bytes(b'mine')
                self.assertIsNone(fetch.available(source))
                for ask in (lambda: fetch.needed({'from': source}, {}), lambda: self.get(source)):
                    with self.assertRaisesRegex(ValueError, re.escape(str(path)) + ' has 4 bytes, 6 arrived.*[Mm]ove it away'):
                        ask()
                self.assertEqual(b'mine', path.read_bytes())
                path.unlink()
                self.answers = [Reply()]
                self.assertEqual(DATA, self.get(source).with_name(path.name).read_bytes())
        self.assertEqual(6, len(self.calls))

    def test_a_night_fetches_a_changed_copy_again(self):
        """One file and a file of a folder, with the same size and with another. What changed is kept beside, once."""
        folders = {'hf:example/model/weights/': 'weights/', 'hf:example/apple/': ''}      # a part of a repository, and all of one
        for source, data in itertools.product((SOURCE, 'https://example.org/a.bin', *folders), (b'mines!', b'mine')):
            listing = lambda: Reply(json.dumps([{'type': 'file', 'path': folders[source] + n, 'size': 6} for n in ('a.bin', 'b.bin')]).encode())
            with self.subTest(source=source, data=data):
                shutil.rmtree(self.cache, ignore_errors=True)
                whole = lambda: [listing(), Reply(), Reply()] if source in folders else [Reply()]
                self.answers = whole()
                entry = {'from': source, 'mark': fetch.mark_of(self.get(source))}
                shutil.rmtree(self.cache)
                self.answers = whole()
                path = fetch.fetch(entry, self.notes.append)['file']
                file = path / 'a.bin' if source in folders else path
                self.assertEqual([], fetch.renew(entry))
                file.write_bytes(DATA)      # touched, and the same content
                self.assertEqual([], fetch.renew(entry))
                file.write_bytes(data)
                for mine in (file, file.parent, fetch._place(file)[0]):       # somebody's own line names it, or its folder
                    self.assertEqual([], fetch.renew(entry, [str(mine)]))
                said = fetch.renew(entry)
                self.assertEqual(1, len(said))
                self.assertRegex(said[0], r'^a\.bin changed after its download and is fetched again\. The changed file stays as .*a\.bin\.changed\.$')
                self.assertEqual([data], [p.read_bytes() for p in self.cache.rglob('*.changed')])
                self.assertFalse(file.exists())
                self.answers = whole()[:2] if source in folders else whole()
                fetch.fetch(entry, self.notes.append)
                self.assertEqual((DATA, []), (file.read_bytes(), self.answers))
                self.assertEqual([], fetch.renew(entry))
                self.cli('clean', '--keep-gb', '0')
                self.assertEqual([data], [p.read_bytes() for p in self.cache.rglob('*.changed')])

    def test_a_night_leaves_what_it_cannot_judge(self):
        """Without a digest the same size says nothing. A file that came with other content than listed has not changed, and a second change stays where it is."""
        self.answers = [Reply()]
        path = self.get()
        path.write_bytes(b'mines!')
        self.assertEqual([], fetch.renew({'from': SOURCE}))
        path.write_bytes(b'mine')
        self.assertEqual(1, len(fetch.renew({'from': SOURCE})))
        self.answers = [Reply()]
        self.get()
        path.write_bytes(b'more')
        self.assertEqual(([], b'more'), (fetch.renew({'from': SOURCE}), path.read_bytes()))
        wrong = 'sha256:' + '0' * 64
        self.answers = [Reply()]
        with self.assertRaisesRegex(ValueError, 'expected'):
            self.get('https://example.org/b.bin', mark=wrong)
        self.assertEqual([], fetch.renew({'from': 'https://example.org/b.bin', 'mark': wrong}))
        self.answers = [Reply(json.dumps([{'type': 'file', 'path': 'weights/a.bin', 'size': 6}]).encode()), Reply()]
        linked = self.get('hf:example/model/weights/') / 'a.bin'
        linked.rename(self.root / 'mine')
        (self.root / 'mine').write_bytes(b'mine')
        linked.symlink_to(self.root / 'mine')
        self.assertEqual([], fetch.renew({'from': 'hf:example/model/weights/'}))
        self.assertTrue(linked.is_symlink())

    def test_replaced_by_its_publisher(self):
        """The old file of a folder goes out of it: what lies in the folder is the model."""
        slot = fetch._slot('hf:example/model/weights/', 'main')
        folder = slot / 'weights'
        self.answers = [Reply(b'old')]
        fetch.download(URL, folder / 'a.bin')
        listing = [{'type': 'file', 'path': 'weights/a.bin', 'size': 6}]
        self.answers = [Reply(json.dumps(listing).encode()), Reply()]
        self.assertEqual(folder, self.get('hf:example/model/weights/'))
        self.assertEqual((['a.bin'], b'old'), (os.listdir(folder), (slot / 'weights-a.bin.other').read_bytes()))
        # The old one stays in its place until the new one is whole.
        self.answers = [HTTPError(URL, 404, 'absent', {}, None)]
        with self.assertRaisesRegex(ValueError, 'HTTP 404'):
            fetch.download(URL, folder / 'a.bin', size=9)
        self.assertEqual(DATA, (folder / 'a.bin').read_bytes())
        self.cli('clean', '--keep-gb', '0')
        self.assertFalse(slot.exists())

    def test_whole_part(self):
        """A download interrupted after the last byte but before the rename can finish without downloading more data."""
        told, silent = [HTTPError(URL, 416, 'Range Not Satisfiable', h, None) for h in ({'Content-Range': 'bytes */6'}, {})]
        for size, asked, answers in ((6, 0, []), (None, 1, [told]), (None, 2, [silent, Reply(b'', Content_Length=6)])):
            with self.subTest(size=size, asked=asked):
                part = self.root / 'a.bin.part'
                part.write_bytes(DATA)
                fetch._remember(part, fetch._stamp(part))
                self.assertEqual(6, fetch.offset_of(self.target, size))
                self.answers, self.calls = answers, []
                self.assertEqual(MARK[7:], fetch.download(URL, self.target, size=size))
                self.assertEqual((['bytes=6-', None][:asked], DATA), ([c[1] for c in self.calls], self.target.read_bytes()))
                self.target.unlink()
        part.write_bytes(DATA)
        fetch._remember(part, fetch._stamp(part))
        self.answers = [silent, Reply(b'', Content_Length=7)]       # there is more, and the server does not give it
        with self.assertRaisesRegex(ValueError, 'HTTP 416'):
            fetch.download(URL, self.target)

    def test_a_folder_ends_with_its_first_fault(self):
        """Cancel queued downloads after the first failure."""
        listing = [{'type': 'file', 'path': f'{n}.bin', 'size': 6} for n in range(9)]
        with patch.object(fetch, 'ThreadPoolExecutor', side_effect=lambda n: ThreadPoolExecutor(1)):
            for fault, error in ((HTTPError(URL, 404, 'absent', {}, None), 'HTTP 404'), (KeyboardInterrupt(), 'interrupted')):
                with self.subTest(error):
                    self.answers, self.calls = [Reply(json.dumps(listing).encode()), fault, *(Reply() for _ in range(8))], []
                    with self.assertRaisesRegex(ValueError, error):
                        self.get('hf:example/model/')
                    self.assertLess(len(self.calls), 5)

    def test_a_slow_server_holds_up_nobody(self):
        """Four files arrive side by side under one limit, and the limit holds to the byte."""
        listing = [{'type': 'file', 'path': f'{n}.bin', 'size': 6} for n in range(4)]
        together = threading.Barrier(4, timeout=120)
        class Slow(Reply):
            def read(self, *args):
                if not self.tell():
                    together.wait()
                return super().read(*args)
        for left, whole in ((24, 4), (23, 3)):
            with self.subTest(left):
                shutil.rmtree(self.cache, ignore_errors=True)
                together.reset()
                self.answers = [Reply(json.dumps(listing).encode()), *(Slow() for _ in range(4))]
                budget = fetch.Allowance(left / 1e9, {})
                token = fetch.allowance.set(budget)
                try:
                    with self.assertRaisesRegex(ValueError, 'ran out') if whole < 4 else contextlib.nullcontext():
                        self.get('hf:example/model/')
                finally:
                    fetch.allowance.reset(token)
                self.assertEqual((0, 0), (budget.left, budget.out))
                self.assertEqual(whole, len(list(self.cache.glob('files/*/model/*.bin'))))

    def test_resume(self):
        self.answers = [Reply(b'ab', error=IncompleteRead(b'c'), Content_Length=6),
                        Reply(b'def', 206, Content_Range='bytes 3-5/6')]
        with self.assertRaisesRegex(ValueError, 'stopped.*retry'):
            fetch.download(URL, self.target, MARK, 6)
        self.assertFalse(self.target.exists())
        self.assertEqual(fetch.download(URL, self.target, MARK, 6), MARK[7:])
        self.assertEqual(self.calls[-1][1], 'bytes=3-')
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_wrong_length(self):
        self.answers = [Reply(b'ab', Content_Length=6), Reply()]
        with self.assertRaisesRegex(ValueError, 'Received 2 bytes, expected 6'):
            fetch.download(URL, self.target)
        self.assertFalse(self.target.exists())
        fetch.download(URL, self.target, size=6)
        self.assertEqual(self.calls[-1][1], 'bytes=2-')
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_long_reply(self):
        self.answers = [Reply(DATA + b'g'), Reply()]
        with self.assertRaisesRegex(ValueError, 'has 7 bytes, the list says 6. It was replaced'):
            fetch.download(URL, self.target, size=6)
        self.assertFalse(self.target.exists())
        self.assertEqual(fetch.download(URL, self.target, size=6), MARK[7:])
        self.assertIsNone(self.calls[-1][1])

    def test_full_disk(self):
        self.answers = [Reply(b'ab', error=OSError(28, 'No space left on device'), Content_Length=6),
                        Reply(b'cdef', 206, Content_Range='bytes 2-5/6')]
        with self.assertRaisesRegex(ValueError, 'disk and network and retry') as caught:
            fetch.download(URL, self.target, size=6)
        self.assertEqual(fetch.shortage(caught.exception), 'The disk is full')
        self.assertEqual(fetch.download(URL, self.target, size=6), MARK[7:])
        self.assertEqual(self.calls[-1][1], 'bytes=2-')

    def test_wrong_range(self):
        self.answers = [Reply(b'ab', Content_Length=6), Reply(b'cdef', 206, Content_Range='bytes 1-5/6')]
        with self.assertRaisesRegex(ValueError, 'expected 6'):
            fetch.download(URL, self.target, size=6)
        with self.assertRaisesRegex(ValueError, 'Wrong byte range'):
            fetch.download(URL, self.target, size=6)
        self.assertFalse(self.target.exists())

    def test_interrupt(self):
        self.answers = [Reply(b'ab', error=KeyboardInterrupt()), Reply(b'cdef', 206, Content_Range='bytes 2-5/6')]
        with self.assertRaisesRegex(ValueError, 'interrupted.*resume'):
            fetch.download(URL, self.target)
        self.assertEqual(fetch.download(URL, self.target), MARK[7:])
        self.assertEqual(self.calls[-1][1], 'bytes=2-')

    def test_wait(self):
        ready, second, finished = Event(), Event(), Event()
        lock = fetch._lock

        def attempting(*args, **kwargs):
            if ready.is_set():
                second.set()
            return lock(*args, **kwargs)

        def slow():
            ready.set()
            self.assertTrue(second.wait(30), 'Second download never reached the lock')
            self.assertFalse(finished.wait(.2), 'Second download did not wait')
            return Reply()

        def repeat():
            self.assertTrue(ready.wait(30), 'First download did not start')
            try:
                return fetch.download(URL, self.target)
            finally:
                finished.set()

        self.answers = [slow]
        with patch.object(fetch, '_lock', attempting), ThreadPoolExecutor(1) as pool:
            result = pool.submit(repeat)
            self.assertEqual(fetch.download(URL, self.target), result.result())
        self.assertEqual(len(self.calls), 1)

    def test_read_only_cache(self):
        self.target.write_bytes(DATA)
        self.cache.write_bytes(b"not a folder")
        self.assertEqual(fetch.mark_of(self.target), MARK)
        self.assertEqual(self.get(str(self.target), mark=MARK), self.target)
        self.assertEqual(self.log.getvalue(), "")
        self.target.unlink()
        with self.assertRaises(FileNotFoundError):
            fetch.mark_of(self.target)

    def test_hash_once(self):
        self.answers = [Reply()]
        with patch.object(fetch, '_hash', side_effect=AssertionError('read twice')):
            self.assertEqual(fetch.download(URL, self.target), MARK[7:])
            self.assertEqual(fetch.mark_of(self.target), MARK)
        self.assertIn(MARK[7:], (self.cache / 'marks.json').read_text(encoding='utf-8'))
        stamp = self.target.stat().st_mtime_ns
        self.target.write_bytes(b'ABCDEF')
        os.utime(self.target, ns=(stamp, stamp + 10**10))
        self.assertNotEqual(fetch.mark_of(self.target), MARK)
        self.target.write_bytes(DATA + b'g')
        os.utime(self.target, ns=(stamp, stamp + 10**10))
        self.assertEqual(fetch.mark_of(self.target), 'sha256:' + sha256(DATA + b'g').hexdigest())

    def cli(self, *args):
        entries = {'one': {'from': SOURCE, 'with': {'draft': URL}}, 'two': {'from': URL}}
        reader = SimpleNamespace(read=lambda: {'files': entries})
        with patch.dict(sys.modules, read_lists=reader), patch.object(sys, 'argv', ['fetch.py', *args]):
            with redirect_stdout(io.StringIO()) as out:
                fetch.main()
        return out.getvalue()

    def test_a_list_that_cannot_be_read(self):
        """The reader's own sentence, and nothing is looked at or taken away."""
        def read():
            raise ValueError("bounds.jsonl:1: no JSON object. Mend the line.")
        with patch.dict(sys.modules, read_lists=SimpleNamespace(read=read)), patch.object(sys, 'argv', ['fetch.py', 'list']), \
                patch('sys.stderr', io.StringIO()) as err, self.assertRaises(SystemExit) as end:
            fetch.main()
        self.assertEqual((2, True), (end.exception.code, "bounds.jsonl:1: no JSON object" in err.getvalue()))

    def test_list_clean(self):
        self.answers = [Reply(), Reply()]
        self.cli('one', 'two')
        old, recent = self.get().parent, self.get(URL).parent
        os.utime(old, (10, 10))
        listed = self.cli('list')
        self.assertIn(f'one 0.000006 MB in {old.name} 6 bytes', listed)
        self.assertIn(f'one two 0.000006 MB in {recent.name} 6 bytes', listed)
        self.assertEqual(self.cli('clean', '--keep-gb', '0.000000006'), listed + f'{old.name} removed\n')
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())

    def test_what_others_have_there_is_not_counted(self):
        """A large file of somebody else does not push out a model, and a file that cannot go is said, with what is still too much."""
        self.answers = [Reply(), Reply()]
        paths = self.get(), self.get(URL)
        paths[0].with_name('mine').write_bytes(b'x' * 1000)
        self.cli('clean', '--keep-gb', '0.00000005')
        self.assertTrue(all(path.exists() for path in paths))
        def held(path, *args, **kw):
            raise PermissionError(13, 'in use', str(path))
        with patch.object(Path, 'unlink', held):
            out = self.cli('clean', '--keep-gb', '0.000000006')
        self.assertTrue(all(f'{path} stays. ' in out for path in paths), out)
        self.assertIn('6 bytes more than asked are still there.', out)
        self.assertNotIn('removed', out)

    def test_bytes_that_cannot_be_proved_are_said(self):
        """They can be what fills the disk: a download of many gigabytes whose program was killed."""
        self.answers = [Reply()]
        path = self.get()
        path.with_name('mine').write_bytes(b'x' * 1000)
        part = fetch._slot(URL, 'main') / 'a.bin.part'
        part.parent.mkdir(parents=True)
        part.write_bytes(b'x' * 30)
        fetch._remember(part, ['part', part.stat().st_ino])
        listed = self.cli('list')
        self.assertIn(f'one 0.000006 MB in {path.parent.name} 6 bytes and 1000 bytes the cache cannot verify as its own', listed)
        self.assertIn(f'one two 0 MB in {part.parent.name} 0 bytes and 30 bytes the cache cannot verify as its own', listed)

    def test_replaced_while_others_go(self):
        """Each file is looked at again right before it goes: many large ones take their time."""
        self.answers = [Reply(), Reply()]
        first = self.get('https://example.org/x-00001-of-00002.gguf')
        second, unlink = first.with_name('x-00002-of-00002.gguf'), Path.unlink
        self.assertTrue(second.is_file())
        def replaced(path, *args, **kw):
            if path == first:
                second.write_bytes(b'mine')
            return unlink(path, *args, **kw)
        with patch.object(Path, 'unlink', replaced):
            self.cli('clean', '--keep-gb', '0')
        self.assertEqual((False, b'mine'), (first.exists(), second.read_bytes()))

    def test_what_is_left_of_a_folder_is_not_the_model(self):
        """Somebody changed one file of it. The cleaning takes the others, and the next run fetches the model again instead of starting without it."""
        named = {'from': 'hf:example/model/', 'mark': 'name:example/model'}
        files = [{'type': 'file', 'path': n, 'size': 6} for n in ('a.bin', 'b.bin')]
        self.answers = [Reply(json.dumps(files).encode(), X_Repo_Commit='abc'), Reply(), Reply()]
        with patch.object(fetch, 'ThreadPoolExecutor', side_effect=lambda n: ThreadPoolExecutor(1)):
            folder = self.get(named['from'], mark=named['mark'])
        self.assertNotEqual(named['mark'], fetch.content_of(named))
        self.assertEqual(folder, fetch.available(named['from']))
        (folder / 'b.bin').write_bytes(b'mine')
        # On a full disk the note cannot grow before the files are gone.
        with patch.object(fetch, '_remember', wraps=fetch._remember, side_effect=[OSError(28, 'No space left on device'), DEFAULT]):
            self.cli('clean', '--keep-gb', '0')
        self.assertEqual(['b.bin'], os.listdir(folder))
        self.assertEqual(named['mark'], fetch.content_of(named))
        self.assertIsNone(fetch.available(named['from']))

    @unittest.skipIf(os.name == 'nt' or getattr(os, 'geteuid', int)() == 0, 'needs a file that this user cannot open')
    def test_a_lock_of_another_account(self):
        import places
        self.answers = [Reply()]
        path = self.get()
        with patch.object(places, 'LOCKS', self.root / 'others'):
            places.LOCKS.mkdir()
            lock = places.LOCKS / '0123456789.lock'
            lock.write_bytes(b'')
            lock.chmod(0)
            with self.assertRaisesRegex(SystemExit, '0123456789.lock'):
                self.cli('clean', '--keep-gb', '0')
        self.assertTrue(path.exists())

    def test_a_folder_with_its_note_alone(self):
        self.answers = [Reply()]
        path = self.get()
        path.unlink()
        self.cli('clean', '--keep-gb', '0')
        self.assertFalse(path.parent.exists())

    def test_programs_are_named(self):
        program = self.cache / 'releases/id-example/program'
        photos = self.cache / 'releases/photos'
        for folder in (photos, program):
            folder.mkdir(parents=True)
            (folder / 'engine').write_bytes(b'12345')
            if folder == photos:        # a folder of that name can be somebody's own
                self.assertNotIn('programs', self.cli('list'))
        for command in ('list', 'clean'):
            self.assertIn(f'{self.cache.resolve() / "releases"} 5 bytes of programs. Delete old ones by hand.', self.cli(command))
        self.assertTrue((program / 'engine').exists())

    def test_clean_leaves_what_others_put_there(self):
        """It takes away what it wrote down before it wrote it, by the exact name. A name alike, a link, a folder and the notes of an engine stay."""
        self.answers = [Reply()]
        path = self.get()
        mine = {'a.bin.part', 'a.bin.other', 'a.bin.notes', 'a.bin_backup', 'a.bin.xnnpack_cache', 'my notes.txt'}
        for name in mine:
            path.with_name(name).write_bytes(b'mine')
        path.with_name('empty').mkdir()
        other = self.cache / 'files/family-0123456789abcdef/photo'
        other.parent.mkdir()
        other.write_bytes(b'mine')
        out = self.cli('clean', '--keep-gb', '0')
        self.assertEqual([1, 1], [out.count(f'keeps {n} files that this program cannot prove to be its own.') for n in (1, len(mine))])
        self.assertEqual(mine | {'empty'}, set(os.listdir(path.parent)))
        self.assertEqual(b'mine', other.read_bytes())
        self.assertIsNone(fetch.available(SOURCE))      # what an engine wrote beside a model is not the model
        path.write_bytes(b'mine too')       # under the name of a file that is gone
        self.cli('clean', '--keep-gb', '0')
        self.assertEqual(b'mine too', path.read_bytes())

    def test_clean_leaves_a_replacement(self):
        self.answers = [Reply()]
        path = self.get()
        path.write_bytes(b'my own')
        os.utime(path, (10, 10))
        self.assertIn('keeps 1 files', self.cli('clean', '--keep-gb', '0'))
        self.assertEqual(b'my own', path.read_bytes())

    def test_clean_takes_its_own_parts(self):
        self.answers = [Reply(b'ab', error=KeyboardInterrupt()), Reply(b'other content')]
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            self.get()
        with self.assertRaisesRegex(ValueError, 'expected sha256:0.*move it away to fetch it again'):
            self.get(URL, mark='sha256:' + '0' * 64)
        self.assertEqual({'a.bin.part', 'a.bin'}, {p.name for p in self.cache.glob('files/*/a.bin*')})
        self.assertNotIn('keeps', self.cli('clean', '--keep-gb', '0'))
        self.assertEqual([], list(self.cache.glob('files/*')))

    def test_a_part_whose_writer_was_killed(self):
        """Its number is all that is known of it, and a file made later can have the same one. It stays, and the next fetch goes on with it."""
        part = fetch._slot(SOURCE, 'main') / 'a.bin.part'
        part.parent.mkdir(parents=True)
        part.write_bytes(DATA[:2])
        fetch._remember(part, ['part', part.stat().st_ino])
        self.assertIn("'a.bin.part'", self.cli('clean', '--keep-gb', '0'))
        self.assertEqual(DATA[:2], part.read_bytes())
        self.answers = [Reply(DATA[2:], 206, Content_Range=f'bytes 2-{len(DATA) - 1}/{len(DATA)}')]
        self.assertEqual(DATA, self.get().read_bytes())

    def test_used_again_by_its_digest(self):
        """A copy that was fetched when only its name was known is used, so it does not go first."""
        self.answers = [Reply()]
        path = self.get()
        os.utime(path.parent, (10, 10))
        self.assertEqual(path, self.get(mark=fetch.mark_of(path)))
        self.assertGreater(path.parent.stat().st_mtime, 1000)

    def test_marks_of_somebody_else(self):
        """A file of that name on a disk that holds other things too is neither used nor written."""
        path, note = self.root / 'b.bin', self.cache / 'marks.json'
        path.write_bytes(DATA)
        self.cache.mkdir(exist_ok=True)
        wanted = 'sha256:' + sha256(DATA).hexdigest()
        for text in ('[1]', '{"a": 1}', '{"a": [1, 2]}', '"text"'):
            with self.subTest(text):
                note.write_text(text, encoding='utf-8')
                self.assertEqual(wanted, fetch.mark_of(path))
                self.assertEqual(text, note.read_text(encoding='utf-8'))

    def test_a_place_that_is_taken(self):
        """A file that somebody put where a download goes is neither replaced nor added to nor cleaned away."""
        for name in ('a.bin', 'a.bin.part'):
            with self.subTest(name):
                self.answers = [Reply()]
                taken = fetch._slot(SOURCE, 'main') / name
                taken.parent.mkdir(parents=True, exist_ok=True)
                taken.write_bytes(b'mine')
                with self.assertRaisesRegex(ValueError, 'there already'):
                    self.get(bytes=6)
                self.cli('clean', '--keep-gb', '0')
                self.assertEqual(b'mine', taken.read_bytes())
                taken.unlink()

    def test_links_are_not_followed(self):
        """Neither the note of a folder nor a file beside the marks leads this program into somebody else's file."""
        theirs = self.root / 'journal'
        theirs.write_bytes(b'mine')
        slot = fetch._slot(SOURCE, 'main')
        slot.mkdir(parents=True)
        (slot / 'photo').write_bytes(b'mine')
        try:
            (slot / fetch.FETCHED).symlink_to(theirs)
        except OSError:
            self.skipTest('Links unavailable')
        (self.cache / 'marks.tmp').symlink_to(theirs)
        self.answers = [Reply(), Reply()]
        with self.assertRaisesRegex(ValueError, 'is a link'):
            self.get()
        self.assertIn('is a link', self.cli('clean', '--keep-gb', '0'))
        path = self.get(URL)
        fetch.mark_of(path)

        path.rename(self.root / 'moved')
        path.symlink_to(self.root / 'moved')
        self.cli('clean', '--keep-gb', '0')
        self.assertEqual((b'mine', DATA, True), (theirs.read_bytes(), (self.root / 'moved').read_bytes(), path.is_symlink()))

    def test_clean_boundary(self):
        files = self.cache / 'files'
        outside = self.root / 'outside'
        path = outside / 'example-0123456789abcdef' / 'a.bin'
        path.parent.mkdir(parents=True)
        path.write_bytes(DATA)
        self.cache.mkdir()
        try:
            files.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('Directory links unavailable')
        self.cli('clean', '--keep-gb', '0')
        self.assertEqual(path.read_bytes(), DATA)
        with self.assertRaisesRegex(ValueError, 'Unsafe cache path'):
            self.get()

    def test_link_inside_cache(self):
        files = self.cache / 'files'
        files.mkdir(parents=True)
        self.target.write_bytes(DATA)
        try:
            (files / 'example-0123456789abcdef').symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest('Directory links unavailable')
        self.cli('clean', '--keep-gb', '0')
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_cli_error(self):
        class Lists(dict):
            def where(self, name, key):
                return 'files.jsonl:7'

        reader = SimpleNamespace(read=lambda: Lists(files={'one': {'from': SOURCE}}))
        self.answers = [Reply(b'', 403)]
        with patch.dict(sys.modules, read_lists=reader), patch.object(sys, 'argv', ['fetch.py', 'one']):
            with self.assertRaisesRegex(SystemExit, 'files.jsonl:7 Ask for access.*python3 next/fetch.py one'):
                fetch.main()

    def test_part_before_and_after_first_byte(self):
        for data in (b'', b'ab'):
            with self.subTest(data=data):
                source = URL + '?' + str(len(data))
                part = fetch._slot(source, 'main') / 'a.bin.part'
                self.answers = [Reply(data, error=KeyboardInterrupt()), Reply()]
                with self.assertRaisesRegex(ValueError, 'interrupted'):
                    self.get(source)
                part.rename(self.root / str(len(data)))
                part.write_bytes(b'mine')
                with self.assertRaisesRegex(ValueError, 'a.bin.part.*Move'):
                    self.get(source)
                self.assertIn('keeps 1 files', self.cli('clean', '--keep-gb', '0'))
                self.assertEqual(part.read_bytes(), b'mine')

    def test_empty_part_reserved(self):
        part = fetch._slot(SOURCE, 'main') / 'a.bin.part'
        def before():
            self.assertEqual(part.read_bytes(), b'')
            self.assertIn(str(part.stat().st_ino), (part.parent / '.fetched').read_text(encoding='utf-8'))
            raise KeyboardInterrupt
        self.answers = [before]
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            self.get()

    def test_new_target(self):
        path = fetch._slot(SOURCE, 'main') / 'a.bin'
        def during():
            path.write_bytes(b'mine')
            return Reply()
        self.answers = [during]
        with self.assertRaisesRegex(ValueError, 'a.bin.*Move'):
            self.get()
        self.assertEqual(path.read_bytes(), b'mine')

    def test_changed_part_during_request(self):
        part = fetch._slot(SOURCE, 'main') / 'a.bin.part'
        def during():
            part.rename(self.root / 'old')
            part.write_bytes(b'mine')
            return Reply()
        self.answers = [Reply(b'a', error=KeyboardInterrupt()), during]
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            self.get()
        with self.assertRaisesRegex(ValueError, 'a.bin.part.*Move'):
            self.get()
        self.assertEqual(part.read_bytes(), b'mine')

    def test_restored_time(self):
        import time
        for replace in [True] if os.name == 'nt' else [True, False]:
            with self.subTest(replace=replace):
                self.answers = [Reply()]
                path = self.get(URL + '?' + str(replace))
                when = path.stat().st_mtime_ns
                time.sleep(.02)
                if replace:
                    path.rename(self.root / 'first')
                path.write_bytes(b'ABCDEF')
                os.utime(path, ns=(when, when))
                self.assertNotEqual(fetch.mark_of(path), MARK)
                self.cli('clean', '--keep-gb', '0')
                self.assertEqual(path.read_bytes(), b'ABCDEF')

    def test_outside_names(self):
        self.answers = [Reply()]
        path = self.get()
        with (path.parent / '.fetched').open('a', encoding='utf-8') as out:
            for name in (str(self.target.resolve()), '../../other'):
                file = path.parent / name
                file.write_bytes(b'mine')
                print(name, *fetch._stamp(file), sep='\t', file=out)
        self.cli('clean', '--keep-gb', '0')
        self.assertFalse(path.exists())
        self.assertEqual([self.target.read_bytes(), (self.cache / 'other').read_bytes()], [b'mine'] * 2)

    def test_empty_neighbor(self):
        self.answers = [Reply()]
        empty = self.get().parent.with_name('private-0123456789abcdef')
        old = empty.with_name('old-0123456789abcdef')
        for folder in (empty, old):
            folder.mkdir()
            os.utime(folder, (1, 1))
        (old / '.fetched').write_bytes(b'gone.bin\n')
        self.cli('clean', '--keep-gb', '0')
        self.assertTrue(empty.is_dir())
        self.assertTrue((old / '.fetched').exists())

    def test_clean_during_download(self):
        import subprocess
        part = fetch._slot(SOURCE, 'main') / 'a.bin.part'
        home = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root))       # whoever measures on this computer has no say here
        class Slow(Reply):
            def read(inner, *args):
                if inner.tell():
                    out = subprocess.check_output([sys.executable, '-B', fetch.__file__, 'clean', '--keep-gb', '0'], env=home,
                                                  encoding='utf-8', timeout=60)
                    self.assertIn(part.parent.name + ' is in use', out)
                    self.assertTrue(part.exists())
                return super().read(*args)
        self.answers = [Slow(b'x' * fetch.BLOCK)]
        self.assertEqual(self.get().stat().st_size, fetch.BLOCK)

    def test_measuring(self):
        import places
        self.answers = [Reply()]
        path = self.get()
        for name in ('here', 'EXAMPLE001'):     # a run on a phone reads the files of this computer before every launch
            with self.subTest(name), patch.object(places, 'LOCKS', self.root / 'locks'), places.hold(name):
                for words in (('clean', '--keep-gb', '0'), ('one',)):       # a file that was replaced would be another one in the middle
                    with self.assertRaisesRegex(SystemExit, 'measuring'):
                        self.cli(*words)
                self.assertIn(path.parent.name, self.cli('list'))
            self.assertTrue(path.exists())

    def test_old_folder(self):
        folder = fetch._slot(SOURCE, 'main')
        folder.mkdir(parents=True)
        path, part = folder / 'a.bin', folder / 'b.part'
        path.write_bytes(DATA)
        part.write_bytes(DATA)
        (folder / '.fetched').write_text(f'a.bin\t6 {path.stat().st_mtime_ns}\nb.part\n', encoding='utf-8')
        self.assertEqual(self.get(), path)
        with self.assertRaisesRegex(ValueError, 'b.part.*Move'):
            fetch.download(URL, folder / 'b')
        out = self.cli('clean', '--keep-gb', '0')
        self.assertIn('keeps 2 files', out)
        self.assertIn('b.part', out)
        self.assertEqual(out.count('by hand'), 1)
        self.assertTrue(path.exists() and part.exists())

    def test_torn_note(self):
        self.answers = [Reply()]
        path = self.get()
        with (path.parent / '.fetched').open('ab') as note:
            note.write(b'broken\t12 \xc3')
        self.cli('clean', '--keep-gb', '0')
        self.assertFalse(path.exists())

    def test_second_name(self):
        slot = fetch._slot(SOURCE, 'main')
        slot.mkdir(parents=True)
        self.target.write_bytes(b'mine')
        os.link(self.target, slot / '.fetched')
        self.answers = [Reply()]
        with self.assertRaisesRegex(ValueError, 'fetched.*link.*away'):
            self.get()
        self.assertEqual(self.target.read_bytes(), b'mine')

    def test_linked_marks(self):
        self.cache.mkdir()
        self.target.write_bytes(b'{}')
        marks = self.cache / 'marks.json'
        file = self.root / 'other'
        file.write_bytes(DATA)
        for link in (os.link, os.symlink):
            with self.subTest(link=link):
                link(self.target, marks)
                self.assertEqual(fetch.mark_of(file), MARK)
                self.assertTrue(marks.samefile(self.target))
                self.assertEqual(self.target.read_bytes(), b'{}')
                marks.unlink()

    def test_empty_interruption(self):
        self.answers = [KeyboardInterrupt()]
        with self.assertRaisesRegex(ValueError, 'interrupted'):
            self.get()
        self.cli('clean', '--keep-gb', '0')
        self.assertFalse(fetch._slot(SOURCE, 'main').exists())

    def test_linked_parent(self):
        self.answers = [Reply()]
        folder = self.get().parent
        other = self.root / 'other'
        other.mkdir()
        (folder / 'link').symlink_to(other, target_is_directory=True)
        mine = other / 'mine'
        mine.write_bytes(b'mine')
        with (folder / '.fetched').open('a', encoding='utf-8') as out:
            print('link/mine', *fetch._stamp(mine), sep='\t', file=out)
        self.cli('clean', '--keep-gb', '0')
        self.assertEqual(mine.read_bytes(), b'mine')

    def test_no_hard_links(self):
        self.answers = [Reply()]
        with patch.object(os, 'link', side_effect=PermissionError()):
            path = self.get(URL)
            self.assertEqual(path.read_bytes(), DATA)
            self.test_new_target()


if __name__ == "__main__":
    unittest.main()
