import io
import json
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

from backend.model_identity import _NoRedirect, get_local_model_digest


class ModelIdentityTest(unittest.TestCase):
    def test_same_tag_changed_weights_produce_different_identity(self):
        model = 'qwen3.5:4b'
        payloads = [
            {'models': [{'name': model, 'model': model, 'digest': 'A' * 64}]},
            {'models': [{'name': model, 'model': model, 'digest': 'b' * 64}]},
        ]
        requests = []
        def open_request(request, **kwargs):
            requests.append((request.full_url, kwargs['timeout']))
            return io.BytesIO(json.dumps(payloads.pop(0)).encode('utf-8'))
        handlers = []
        def build(*args):
            handlers.append(args)
            return SimpleNamespace(open=open_request)
        with patch('backend.model_identity.urllib.request.build_opener', side_effect=build):
            first = get_local_model_digest(model)
            second = get_local_model_digest(model)
        self.assertEqual(first, 'sha256:' + 'a' * 64)
        self.assertEqual(second, 'sha256:' + 'b' * 64)
        self.assertNotEqual(first, second)
        self.assertEqual(requests, [('http://127.0.0.1:11434/api/tags', 5.0)] * 2)
        self.assertTrue(all(isinstance(items[0], urllib.request.ProxyHandler) and
                            items[0].proxies == {} and isinstance(items[1], _NoRedirect)
                            for items in handlers))

    def test_latest_alias_matches_only_same_model(self):
        payload = {'models': [
            {'name': 'reg.example:443/team/model:latest', 'digest': '1' * 64},
            {'name': 'qwen3:14b', 'digest': '2' * 64},
        ]}
        def open_request(request, **kwargs):
            return io.BytesIO(json.dumps(payload).encode())
        with patch('backend.model_identity.urllib.request.build_opener',
                   return_value=SimpleNamespace(open=open_request)):
            self.assertEqual(get_local_model_digest('reg.example:443/team/model'), 'sha256:' + '1' * 64)
            self.assertIsNone(get_local_model_digest('qwen3'))
            self.assertEqual(get_local_model_digest('qwen3:14b'), 'sha256:' + '2' * 64)

    def test_missing_ambiguous_and_invalid_identity_never_enable_reuse(self):
        cases = [
            {}, {'models': None}, {'models': []},
            {'models': [{'name': 'other:latest', 'digest': 'a' * 64}]},
            {'models': [{'name': 'x:latest', 'digest': 'not-a-digest'}]},
            {'models': [{'name': 'x:latest', 'model': 'other:latest', 'digest': 'a' * 64}]},
            {'models': [{'name': 'x:latest', 'digest': 'a' * 64},
                        {'name': 'x:latest', 'digest': 'b' * 64}]},
        ]
        for payload in cases:
            with self.subTest(payload=payload), patch('backend.model_identity.urllib.request.build_opener',
                    return_value=SimpleNamespace(open=lambda request, **kwargs: io.BytesIO(json.dumps(payload).encode()))):
                self.assertIsNone(get_local_model_digest('x'))

    def test_unavailable_bad_json_and_redirect_fail_closed(self):
        def error(request, **kwargs):
            raise urllib.error.URLError('unavailable')
        def redirect(request, **kwargs):
            raise urllib.error.HTTPError(request.full_url, 302, 'redirect', {}, None)
        for opener in (error, redirect, lambda request, **kwargs: io.BytesIO(b'{broken')):
            with self.subTest(opener=opener), patch('backend.model_identity.urllib.request.build_opener',
                    return_value=SimpleNamespace(open=opener)):
                self.assertIsNone(get_local_model_digest('x'))
        self.assertIsNone(_NoRedirect().redirect_request(None, None, 302, 'redirect', {}, 'https://example.com'))

    def test_invalid_requested_name_does_not_query_service(self):
        with patch('backend.model_identity.urllib.request.build_opener') as build:
            for model in ('', ' x ', None, 123):
                self.assertIsNone(get_local_model_digest(model))
        build.assert_not_called()


if __name__ == '__main__':
    unittest.main()
