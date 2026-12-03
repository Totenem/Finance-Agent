from __future__ import annotations

import httpx


class FacebookError(RuntimeError):
    pass


class FacebookPublisher:
    channel = "facebook"

    def __init__(self, page_id: str, access_token: str, client: httpx.Client | None = None, version: str = ""):
        self.page_id, self.token = page_id, access_token
        self.http = client or httpx.Client(timeout=20)
        self.prefix = f"/{version}" if version else ""

    @property
    def enabled(self) -> bool:
        return bool(self.page_id and self.token)

    def send(self, text: str) -> str:
        r = self.http.post(
            f"https://graph.facebook.com{self.prefix}/{self.page_id}/feed",
            data={"message": text, "access_token": self.token},
        )
        if r.status_code != 200:
            try:
                err = r.json().get("error", {})
                detail = f"code={err.get('code')} sub={err.get('error_subcode')} msg={err.get('message', '')[:200]}"
            except ValueError:
                detail = r.text[:200]
            raise FacebookError(f"Facebook feed post HTTP {r.status_code}: {detail}")
        return str(r.json().get("id", ""))
