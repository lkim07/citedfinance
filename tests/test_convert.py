"""웹 페이지로 받은 공시(.mht, .htm) -> PDF (피드백 3.1, decision 064).

렌더링 테스트는 WeasyPrint와 시스템 라이브러리(Pango)가 있어야 한다: 없으면 건너뛴다.
"""

import hashlib
import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "ingest"))

import convert  # noqa: E402

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d4944415478da63f8cfc0f01f0005000201a3a1f4a00000000049454e44ae426082")
COVER = ["Form 10-K", "For the fiscal year ended June 29, 2025", "LAM RESEARCH CORPORATION",
         "(Exact name of registrant as specified in its charter)"]


def mhtml(html: str, parts: dict[str, tuple[bytes, str]] | None = None) -> bytes:
    msg = EmailMessage()
    msg["MIME-Version"] = "1.0"
    msg.set_type("multipart/related")
    page = EmailMessage()
    page.set_content(html, subtype="html", charset="utf-8", cte="quoted-printable")
    page["Content-Location"] = "https://www.sec.gov/Archives/filing.htm"
    msg.attach(page)
    for location, (body, mime) in (parts or {}).items():
        part = EmailMessage()
        main, sub = mime.split("/")
        part.set_content(body, maintype=main, subtype=sub)
        part["Content-Location"] = location
        msg.attach(part)
    return bytes(msg)


def cover_html(extra: str = "") -> str:
    return "<html><body>" + "".join(f"<p>{line}</p>" for line in COVER) + extra + "</body></html>"


def renders():
    try:
        convert.html_to_pdf("<p>x</p>")
    except Exception as e:  # noqa: BLE001 - WeasyPrint나 Pango가 없는 환경 (CI)
        pytest.skip(f"WeasyPrint not available: {e}")


def test_unpack_finds_the_page_and_its_parts():
    html, parts, base = convert.unpack_mhtml(mhtml("<p>hi</p>", {"https://x/logo.png": (PNG, "image/png")}))
    assert "hi" in html and base == "https://www.sec.gov/Archives/filing.htm"
    assert parts["https://x/logo.png"] == (PNG, "image/png")


def test_mht_without_a_page_is_refused():
    msg = EmailMessage()
    msg.set_content("just text")
    with pytest.raises(convert.ConvertError):
        convert.unpack_mhtml(bytes(msg))


def test_suffixes():
    assert convert.is_web("AMZN-10K.MHT") and convert.is_web("x.htm") and not convert.is_web("x.pdf")


def test_embedded_image_is_used_and_nothing_else_is_fetched(tmp_path):
    renders()
    import pymupdf

    secret = tmp_path / "leak.css"
    secret.write_text('body::before { content: "LEAKED" }')
    html = cover_html(f'<img src="https://x/logo.png"><img src="https://example.com/other.png">'
                      f'<link rel="stylesheet" href="file://{secret}">'
                      '<img src="http://169.254.169.254/latest/meta-data/">')
    pdf = convert.to_pdf("f.mht", mhtml(html, {"https://x/logo.png": (PNG, "image/png")}))
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = doc[0].get_text()
        assert "LAM RESEARCH CORPORATION" in text
        assert "LEAKED" not in text  # 서버의 파일은 읽지 않는다
        assert len(doc[0].get_images()) == 1  # 파일 안의 그림만. 바깥 주소, 메타데이터 주소는 가져오지 않는다


# --- 업로드 API ---------------------------------------------------------------------------

from test_uploads import client, folder  # noqa: E402,F401  (같은 픽스처: 임시 DB, 가짜 워커, 로그인 대신)


def send(client, name, data, mime="multipart/related"):
    return client.post("/companies/lrcx/documents", files={"file": (name, data, mime)})


def test_upload_mht_becomes_a_pdf_and_keeps_the_original_hash(client, tmp_path):
    renders()
    data = mhtml(cover_html())
    r = send(client, "lam-10k.mht", data)
    assert r.status_code == 202, r.text
    doc = r.json()["document"]
    assert doc["doc_id"] == "lrcx-10k-fy2025" and doc["sha256"] == hashlib.sha256(data).hexdigest()
    assert (tmp_path / "uploads" / "lrcx" / "lrcx-10k-fy2025.pdf").read_bytes()[:5] == b"%PDF-"
    assert list((tmp_path / "uploads" / "_tmp").iterdir()) == []  # 임시 파일과 변환 파일이 남지 않는다
    again = send(client, "lam-10k.mht", data)  # 변환한 PDF는 매번 다르지만 원래 파일이 같으면 같은 문서다
    assert again.status_code == 200 and again.json()["created"] is False


def test_upload_htm(client):
    renders()
    r = send(client, "lam-10k.htm", cover_html().encode(), "text/html")
    assert r.status_code == 202 and r.json()["document"]["doc_type"] == "10-K"


def test_broken_mht_says_why(client, tmp_path):
    r = send(client, "broken.mht", b"this is not a web archive")
    assert r.status_code == 400 and "convert" in r.json()["detail"]
    assert list((tmp_path / "uploads" / "_tmp").iterdir()) == []
