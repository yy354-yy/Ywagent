from io import BytesIO
from unittest import TestCase
from unittest.mock import patch

from fastapi import UploadFile
from PIL import Image
from starlette.datastructures import Headers

from backend.core.api.v1 import conversation as api
from backend.shared.common.errors import ApiError


def upload(name, data, mime='application/octet-stream'):
    return UploadFile(BytesIO(data), filename=name, headers=Headers({'content-type': mime}))


def extract(*uploads):
    return api.extract_chat_attachments(list(uploads), user=object())['data']


class AttachmentTests(TestCase):
    def test_chat_permission_required(self):
        from inspect import signature
        from types import SimpleNamespace
        from backend.shared.security import deps

        check = signature(api.extract_chat_attachments).parameters['user'].default.dependency
        request = SimpleNamespace(url=SimpleNamespace(path='/conversations/attachments/extract'))
        user = SimpleNamespace(permission_codes=frozenset())
        with patch.object(deps, '_resolve_request_identity', return_value=user), patch.object(deps, '_audit_denied'):
            with self.assertRaises(ApiError) as error:
                check(request)
            self.assertEqual(error.exception.details['required'], 'agent:chat')
            user.permission_codes = frozenset({'agent:chat'})
            self.assertIs(check(request), user)

    def test_mixed_batch(self):
        rows = extract(upload('test.log', b'error at 12:10'), upload('bad.pdf', b'bad'),
                       upload('bad.docx', b'bad'), upload('bad.png', b'ok'),
                       upload('bad.txt', b'\x00'), upload('bad.txt', b'ok', 'image/png'))['attachments']
        self.assertEqual(rows[0]['text'], 'error at 12:10')
        self.assertEqual(len(rows), 6)
        for row in rows[1:]:
            self.assertTrue(row['error'])
            self.assertEqual(row['chars'], 0)
            self.assertFalse(row['text'])

    def test_size_count_and_empty(self):
        with patch.object(api, '_CHAT_MAX_BYTES', 4):
            f = upload('big.txt', b'12345678')
            rows = extract(f, upload('empty.txt', b''))['attachments']
            self.assertEqual(f.file.tell(), 5)
            self.assertTrue(all(row['error'] for row in rows))
        with self.assertRaises(ApiError):
            extract(*[upload('file.txt', b'x') for _ in range(7)])

    def test_text_limits_include_marker(self):
        data = extract(upload('a.txt', b'a' * 96001), upload('b.txt', b'b' * 96000), upload('c.txt', b'c'))
        a, b, c = data['attachments']
        self.assertTrue(a['truncated'])
        self.assertEqual(len(a['text']), a['chars'])
        self.assertEqual(a['chars'] + b['chars'], 192000)
        self.assertEqual(data['total_chars'], 192000)
        self.assertTrue(c['error'])

    def test_scanned_pdf_has_pages_and_counted_note(self):
        buf = BytesIO()
        page = Image.new('RGB', (8, 8), 'white')
        page.save(buf, 'PDF', save_all=True, append_images=[page.copy()])
        with patch.object(api, '_CHAT_PDF_MAX_PAGES', 1):
            result = extract(upload('scan.pdf', buf.getvalue(), 'application/pdf'))
        image, note = result['attachments']
        self.assertTrue(image['data_url'].startswith('data:image/png;base64,'))
        self.assertTrue(note['truncated'])
        self.assertEqual(result['total_chars'], len(note['text']))

    def test_image_content_and_budget(self):
        buf = BytesIO()
        Image.new('RGB', (4, 4)).save(buf, 'PNG')
        with patch.object(api, '_CHAT_MAX_IMAGES', 1):
            bad, good, extra = extract(*(upload(n, buf.getvalue()) for n in ['a.jpg', 'b.png', 'c.png']))['attachments']
        self.assertTrue(bad['error'])
        self.assertTrue(good['data_url'].startswith('data:image/png;base64,'))
        self.assertEqual(good['chars'], 0)
        self.assertTrue(extra['error'])
