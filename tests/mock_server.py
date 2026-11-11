"""run.py の動作確認用の偽 Chat Completions サーバー（トークン・リクエスト消費なし）。

検査対象の文章に含まれる合言葉で応答を切り替える:
  - 「Excelで年齢」→ 1回目は 429、2回目で正常応答（リトライ確認）
  - 「SQLのこのエラー」→ 常に 500（リトライ上限→判定不能）
  - 「JSONに変換して」→ 壊れたJSON（判定不能）
  - 「LINEで送る」→ ```json フェンス付き・前置きありの応答（取り出し確認）
  - それ以外 → 簡易ルールで判定した正常応答（電話番号っぽい数字があれば true）

    python tests/mock_server.py 8765
"""
import json
import re
import sys
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer

seen = Counter()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers.get("Authorization", "").startswith("Bearer "), "認証ヘッダがない"
        text = req["messages"][-1]["content"]
        seen[text] += 1
        if "Excelで年齢" in text and seen[text] == 1:
            return self._send(429, {"error": {"message": "rate limited"}})
        if "SQLのこのエラー" in text:
            return self._send(500, {"error": {"message": "internal"}})
        if "JSONに変換して" in text:
            content = '{"contains_pii": true, "items": [{"type": "name", "text": "途中で切れ'
        else:
            m = re.search(r"0\d{1,4}-?\d{1,4}-?\d{4}", text)
            obj = {"contains_pii": bool(m), "items": [{"type": "phone", "text": m.group()}] if m else []}
            content = json.dumps(obj, ensure_ascii=False)
            if "LINEで送る" in text:
                content = "判定結果です。\n```json\n" + content + "\n```"
        self._send(200, {
            "id": "mock", "object": "chat.completion", "created": 0, "model": req["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(text), "completion_tokens": len(content), "total_tokens": len(text) + len(content)},
        })


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
