"""Real socket checks for tunneled map response framing and compression."""
import gzip
import http.client
import json
import threading
import unittest
from contextlib import closing
from server import DashboardServer, Handler


class FixtureHandler(Handler):
    def respond(self, head):
        if self.path == '/fixture':
            self.send_body(json.dumps({'values': list(range(2000))}).encode(),
                           'application/json', head)
        elif self.path == '/image':
            self.send_body(b'png-data' * 200, 'image/png', head)
        else:
            self.send_body(b'{"error":"missing"}', 'application/json', head, 404)

    def log_message(self, *args):
        pass


class DashboardHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = DashboardServer(('127.0.0.1', 0), FixtureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def connection(self):
        return http.client.HTTPConnection(*self.server.server_address, timeout=5)

    def test_compressed_json_then_second_request_reuses_same_socket(self):
        with closing(self.connection()) as c:
            c.request('GET', '/fixture', headers={'Accept-Encoding': 'gzip'})
            response = c.getresponse()
            self.assertEqual(response.version, 11)
            self.assertEqual(response.getheader('Content-Encoding'), 'gzip')
            body = response.read()
            self.assertEqual(len(body), int(response.getheader('Content-Length')))
            self.assertEqual(json.loads(gzip.decompress(body))['values'], list(range(2000)))
            original_socket = c.sock
            c.request('GET', '/missing')
            response = c.getresponse()
            self.assertEqual(response.status, 404)
            self.assertEqual(json.loads(response.read()), {'error': 'missing'})
            self.assertIs(c.sock, original_socket)

    def test_head_has_same_compressed_length_and_does_not_send_body(self):
        with closing(self.connection()) as c:
            headers = {'Accept-Encoding': 'gzip'}
            c.request('HEAD', '/fixture', headers=headers)
            head = c.getresponse()
            length = int(head.getheader('Content-Length'))
            self.assertEqual(head.read(), b'')
            c.request('GET', '/fixture', headers=headers)
            response = c.getresponse()
            self.assertEqual(len(response.read()), length)

    def test_declined_gzip_and_binary_responses_remain_uncompressed(self):
        with closing(self.connection()) as c:
            c.request('GET', '/fixture', headers={'Accept-Encoding': 'gzip;q=0'})
            response = c.getresponse()
            self.assertIsNone(response.getheader('Content-Encoding'))
            self.assertEqual(len(json.loads(response.read())['values']), 2000)
            c.request('GET', '/image', headers={'Accept-Encoding': 'gzip'})
            response = c.getresponse()
            self.assertIsNone(response.getheader('Content-Encoding'))
            self.assertEqual(response.read(), b'png-data' * 200)

    def test_rejected_post_body_cannot_be_reused_as_another_request(self):
        with closing(self.connection()) as c:
            c.request('POST', '/api/transport/simulate', body=b'{}',
                      headers={'Content-Length': '3000000'})
            response = c.getresponse()
            self.assertEqual(response.status, 400)
            self.assertEqual(response.getheader('Connection'), 'close')
            self.assertIn('error', json.loads(response.read()))
            self.assertIsNone(c.sock)


if __name__ == '__main__':
    unittest.main()
