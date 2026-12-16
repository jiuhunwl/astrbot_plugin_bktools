from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest


def _load_runtime():
    path = pathlib.Path(__file__).resolve().parents[1] / "bktools_runtime.py"
    name = "bktools_runtime_test"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rt = _load_runtime()


class TrimServerErrorTests(unittest.TestCase):
    """验证《上游错误透传》核心逻辑 _trim_server_error 的提取与脱敏。"""

    def test_json_msg_field(self):
        body = '{"code": 502, "msg": "上游抖音接口超时，请稍后重试", "data": null}'
        self.assertEqual(rt._trim_server_error(body), "上游抖音接口超时，请稍后重试")

    def test_message_field(self):
        self.assertEqual(rt._trim_server_error('{"message": "不可解析的链接"}'), "不可解析的链接")

    def test_error_and_detail_field(self):
        self.assertEqual(rt._trim_server_error('{"error": "服务不可用"}'), "服务不可用")
        self.assertEqual(rt._trim_server_error('{"detail": "上游限流"}'), "上游限流")

    def test_nested_dict_field(self):
        body = '{"error": {"reason": "签名校验失败"}}'
        self.assertEqual(rt._trim_server_error(body), "签名校验失败")

    def test_plain_html_body(self):
        body = "<html><body><h1>502 Bad Gateway</h1><p>nginx/1.18.0</p></body></html>"
        self.assertEqual(rt._trim_server_error(body), "502 Bad Gateway nginx/1.18.0")

    def test_plain_text_body(self):
        self.assertEqual(rt._trim_server_error("Bad Request: missing param"), "Bad Request: missing param")

    def test_empty_body(self):
        self.assertEqual(rt._trim_server_error(""), "")
        self.assertEqual(rt._trim_server_error("   "), "")

    def test_truncation(self):
        long_text = "x" * 500
        result = rt._trim_server_error(long_text)
        self.assertLessEqual(len(result), 301)
        self.assertTrue(result.endswith("…"))

    def test_known_unsafe_content_kept_only_once(self):
        """纯文本里同时出现关键词与普通文本时，只提取一次、不重复拼接。"""
        body = '{"error": "A", "msg": "B", "message": "C"}'
        self.assertIn(rt._trim_server_error(body), ("A", "B", "C"))

    def test_broken_utf8_no_crash(self):
        raw = b"\xff\xfe\x01".decode("utf-8", errors="replace")
        self.assertIsInstance(rt._trim_server_error(raw), str)

    def test_empty_msg_fallback_to_message(self):
        """msg 字段为空时应继续向后查找，回退到 message 字段（回归 bug）。"""
        body = '{"msg": "", "message": "只有message有效"}'
        self.assertEqual(rt._trim_server_error(body), "只有message有效")

    def test_all_known_fields_empty_fallback_to_raw(self):
        """所有已知字段都为空字符串时，回退到原始 JSON 文本。"""
        body = '{"msg": "", "message": "", "error": ""}'
        result = rt._trim_server_error(body)
        self.assertTrue(result)  # 不应为空
        self.assertIn("msg", result)

    def test_int_error_code_passthrough(self):
        """业务字段值为整数错误码时也应能透传（如 error: 502）。"""
        body = '{"msg": "", "message": "", "error": 502}'
        self.assertEqual(rt._trim_server_error(body), "502")


class RequestBytesRetryTests(unittest.IsolatedAsyncioTestCase):
    """4xx 正文透传 + 瞬时 4xx 重试；4xx 不应触发接口熔断。"""

    class _Content:
        def __init__(self, body: bytes) -> None:
            self.body = body

        async def read(self, n: int) -> bytes:
            return self.body

        async def iter_chunked(self, n: int):
            yield self.body

    class _RequestInfo:
        def __init__(self, url: str) -> None:
            self.url = url
            self.real_url = url

    class _Response:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self.headers = {}
            self.request_info = RequestBytesRetryTests._RequestInfo(
                "https://api.example.test/x"
            )
            self.history = ()
            self.content = RequestBytesRetryTests._Content(body)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _Session:
        def __init__(self, response, calls) -> None:
            self.response = response
            self.calls = calls

        def request(self, method, url, **kwargs):
            self.calls[0] += 1
            return self.response

    async def _invoke(self, status: int, body: bytes):
        runtime = rt.RuntimeManager()
        client = rt.SafeHttpClient(runtime, lambda: None)
        calls = [0]
        session = self._Session(self._Response(status, body), calls)

        async def fake_get_session(timeout_sec, user_agent):
            return session

        client.get_session = fake_get_session  # type: ignore[assignment]
        with self.assertRaises(rt.aiohttp.ClientResponseError) as ctx:
            await client.request_bytes(
                "GET",
                "https://api.example.test/x",
                timeout_sec=1,
                user_agent="ua",
                max_response_bytes=4096,
                retries=2,
                backoff_sec=0,
                circuit_threshold=2,
                circuit_recovery_sec=60,
            )
        return calls[0], ctx.exception, runtime

    async def test_403_retried_and_reason_exposed(self):
        calls, err, runtime = await self._invoke(403, '{"error":"API Key无效"}'.encode())
        self.assertEqual(calls, 3)
        self.assertIn("API Key无效", str(err))
        state = runtime.circuits["https://api.example.test/x"]
        self.assertEqual(state.failures, 0)
        self.assertEqual(state.opened_until, 0.0)

    async def test_400_not_retried(self):
        calls, err, _ = await self._invoke(400, b'{"error":"bad param"}')
        self.assertEqual(calls, 1)
        self.assertIn("bad param", str(err))

    async def test_500_retried_and_counted(self):
        calls, _, runtime = await self._invoke(500, b'{"error":"boom"}')
        self.assertEqual(calls, 3)
        self.assertEqual(len(runtime.circuits), 1)


if __name__ == "__main__":
    unittest.main()