"""웹 페이지로 받은 공시(.mht/.mhtml, .htm/.html)를 PDF로 바꾼다 (피드백 3.1, decision 064).

왜 PDF로 바꾸나: 이 앱의 근거는 'PDF의 몇 쪽, 어디'다. 파싱, 인용 라벨(p47), 하이라이트, 표지에서 회사 찾기가
모두 PDF 쪽 번호에 기대고 있다. 업로드할 때 한 번 PDF로 바꾸면 뒤의 파이프라인은 하나도 바뀌지 않는다.

MHTML = 웹 페이지를 파일 하나로 저장한 것. 이메일과 같은 MIME 형식이라 표준 라이브러리(email)로 연다:
HTML 본문 하나 + 이미지 같은 부품들, 부품마다 Content-Location(원래 주소)이 붙어 있다.

보안: 렌더러는 파일 안에 든 부품만 읽는다. 다른 주소(http, file://)는 하나도 가져오지 않는다.
업로드한 HTML이 서버의 파일(file:///etc/passwd)이나 내부 주소(169.254.169.254 = 인스턴스 메타데이터)를
읽게 만들 수 있기 때문이다 (SSRF).
"""

from email import message_from_bytes, policy
from pathlib import PurePosixPath

WEB_SUFFIXES = {".mht", ".mhtml", ".htm", ".html"}


class ConvertError(ValueError):
    """사용자에게 보여 줄 수 있는 변환 실패 이유."""


def is_web(filename: str) -> bool:
    return PurePosixPath(filename.lower()).suffix in WEB_SUFFIXES


def unpack_mhtml(data: bytes) -> tuple[str, dict[str, tuple[bytes, str]], str | None]:
    """(HTML, {주소: (바이트, MIME)}, HTML의 원래 주소)."""
    msg = message_from_bytes(data, policy=policy.default)
    html, base, parts = None, None, {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        location = part.get("Content-Location")
        cid = part.get("Content-ID")
        payload = part.get_content() if part.get_content_maintype() == "text" else part.get_payload(decode=True)
        if part.get_content_type() == "text/html" and html is None:
            html, base = payload, location
            continue
        body = payload.encode("utf-8") if isinstance(payload, str) else payload
        for key in filter(None, [location, f"cid:{cid.strip('<>')}" if cid else None]):
            parts[key] = (body, part.get_content_type())
    if html is None:
        raise ConvertError("no web page inside this .mht file")
    return html, parts, base


def html_to_pdf(html: str, parts: dict[str, tuple[bytes, str]] | None = None, base_url: str | None = None) -> bytes:
    from weasyprint import HTML  # 무거운 import: 웹 파일을 올릴 때만
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    parts = parts or {}

    class OnlyEmbedded(URLFetcher):
        """파일 안의 부품과 data: 주소만 준다. 나머지는 거절 -> 렌더러가 그 리소스만 건너뛰고 계속한다."""

        def fetch(self, url, headers=None):
            if url in parts:
                body, mime = parts[url]
                return URLFetcherResponse(url, body, {"Content-Type": mime})
            if url.startswith("data:"):  # 페이지 안에 직접 들어 있는 작은 이미지: 네트워크를 쓰지 않는다
                from urllib.request import urlopen
                with urlopen(url) as r:  # noqa: S310 - data: 주소만 여기까지 온다
                    return URLFetcherResponse(url, r.read(), {"Content-Type": r.headers.get_content_type()})
            raise ConvertError(f"not fetched: {url[:80]}")

    return HTML(string=html, base_url=base_url or "about:blank", url_fetcher=OnlyEmbedded()).write_pdf()


def to_pdf(filename: str, data: bytes) -> bytes:
    """업로드한 웹 파일 -> PDF 바이트."""
    suffix = PurePosixPath(filename.lower()).suffix
    if suffix in (".mht", ".mhtml"):
        html, parts, base = unpack_mhtml(data)
        return html_to_pdf(html, parts, base)
    if suffix in (".htm", ".html"):
        return html_to_pdf(data.decode("utf-8", errors="replace"))
    raise ConvertError(f"unsupported file type: {suffix}")


def convert_file(src: str, dst: str, filename: str) -> None:
    from pathlib import Path
    Path(dst).write_bytes(to_pdf(filename, Path(src).read_bytes()))


if __name__ == "__main__":
    # 업로드 API가 별도 프로세스로 부른다: 변환이 쓴 메모리(10-K 하나에 수백 MB)가 끝나면 운영체제로 돌아가고,
    # 시간 제한으로 멈출 수 있다. 실패 이유는 stderr 마지막 줄로 알린다
    import sys
    try:
        convert_file(*sys.argv[1:4])
    except ConvertError as e:
        print(f"ConvertError: {e}", file=sys.stderr)
        sys.exit(2)
