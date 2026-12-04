"""PDF/DOCX export of stored standalone cover letters (synthetic data, LLM and Telegram mocked)."""
from __future__ import annotations

import io
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pypdf
import pytest

import app.cli as cli
import app.cover_letter_documents as documents
from app.cover_letter_documents import StoredCoverLetter, cover_letter_filename
from app.storage.telegram_delivery import TelegramDeliveryStorage
from app.telegram.client import parse_callback_data
from tests.test_standalone_cover_letter import RU_DESCRIPTION, Env

REPO = Path(__file__).resolve().parents[1]
UNICODE_FONT = next((p for p in documents._FONT_CANDIDATES if p.exists()), None)  # noqa: SLF001
needs_font = pytest.mark.skipif(UNICODE_FONT is None, reason="no Unicode TrueType font on this system")


class _Docs:
    def __init__(self, client):
        self.documents = []
        client.send_document = self.send_document

    def send_document(self, *, file_path, caption, content_type, chat_id, reply_to_message_id):
        self.documents.append(SimpleNamespace(name=Path(file_path).name, data=Path(file_path).read_bytes(),
                                              caption=caption, content_type=content_type,
                                              reply_to=reply_to_message_id))
        return SimpleNamespace(file_id="f", file_unique_id="u")


def _env(tmp_path, monkeypatch, *, name="Test Candidate"):
    import app.telegram.cover_letter_actions as actions

    monkeypatch.setattr(actions, "_IN_FLIGHT", set())  # isolate from generations left queued by other tests
    env = Env(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "_cover_letter_candidate_name", lambda: name)
    env.docs = _Docs(env.client)
    texts = iter(["Здравствуйте! Я Java Backend Engineer, вариант один.",
                  "Здравствуйте! Я Java Backend Engineer, вариант два."])
    original = cli._generate_standalone_cover_letter  # the Env's mock

    def generate(**kwargs):
        result = original(**kwargs)
        if kwargs["language"] == "ru":
            return result.model_copy(update={"cover_letter": next(texts)})
        return result.model_copy(update={"cover_letter": "Hello! I am a Java Backend Engineer with about seven "
                                                         "years of experience."})

    monkeypatch.setattr(cli, "_generate_standalone_cover_letter", generate)
    env.vacancy("habr", "h1", title="Java-разработчик", company="ООО «Пример»", completeness="FULL",
                analysis_text=f"Title: Java-разработчик\nCompany: ООО «Пример»\nDescription:\n{RU_DESCRIPTION}\n")
    return env


def _file_ops(env):
    _, kw = env.last()
    return [parse_callback_data(b.callback_data)[3] for row in kw["buttons"] for b in row
            if parse_callback_data(b.callback_data)[3][0] in "fd"]


def _docx_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= set(archive.namelist())
        xml = archive.read("word/document.xml").decode("utf-8")
    return " ".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", xml))


@needs_font
def test_russian_pdf_contains_the_exact_letter_in_cyrillic_without_llm_calls(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.click("habr", "h1")
    assert len(env.calls) == 1 and _file_ops(env) == ["f1", "d1"]
    env.click("habr", "h1", "f1")
    assert len(env.calls) == 1  # export never calls the LLM
    (doc,) = env.docs.documents
    assert doc.name == "Test_Candidate_OOO_Primer_Cover_Letter.pdf" and doc.content_type == "application/pdf"
    text = " ".join(pypdf.PdfReader(io.BytesIO(doc.data)).pages[0].extract_text().split())
    assert "Здравствуйте! Я Java Backend Engineer, вариант один." in text
    assert "Вакансия: Java-разработчик, ООО «Пример»" in text and "Test Candidate" in text
    assert "@" not in text and "+7" not in text  # no contact details are added


def test_english_docx_contains_the_exact_letter(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.click("habr", "h1", "en")
    env.click("habr", "h1", "d1")
    (doc,) = env.docs.documents
    assert doc.name.endswith("_Cover_Letter.docx") and "wordprocessingml" in doc.content_type
    text = _docx_text(doc.data)
    assert "Hello! I am a Java Backend Engineer with about seven years of experience." in text
    assert "Position: Java-разработчик, ООО «Пример»" in text


def test_older_message_exports_its_own_version_after_regeneration(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.click("habr", "h1")
    env.click("habr", "h1", "go")  # regenerated: second version, new buttons f2/d2
    assert _file_ops(env) == ["f2", "d2"]
    env.click("habr", "h1", "d1")  # pressed under the older message
    env.click("habr", "h1", "d2")
    first, second = (_docx_text(d.data) for d in env.docs.documents)
    assert "вариант один" in first and "вариант два" not in first and "вариант два" in second
    assert len(env.calls) == 2


def test_export_works_after_restart_and_rejects_foreign_letters(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    env.click("habr", "h1")
    env.storage = TelegramDeliveryStorage(tmp_path / "db.sqlite")  # fresh process state, same database
    env.click("habr", "h1", "d1")
    assert "вариант один" in _docx_text(env.docs.documents[-1].data)
    env.vacancy("habr", "h2", title="Other", company="X", completeness="FULL", analysis_text="Title: Other\n")
    env.click("habr", "h2", "d1")  # letter 1 belongs to h1
    assert len(env.docs.documents) == 1 and "больше недоступно" in env.client.answers[-1]


def test_pdf_without_unicode_font_degrades_to_docx(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(documents, "_FONT_CANDIDATES", ())
    env.click("habr", "h1")
    env.click("habr", "h1", "f1")
    assert env.docs.documents == [] and "Используйте DOCX" in env.client.answers[-1]
    env.click("habr", "h1", "d1")
    assert len(env.docs.documents) == 1


def test_missing_candidate_name_is_omitted_not_invented(tmp_path, monkeypatch):
    env = _env(tmp_path, monkeypatch, name=None)
    env.click("habr", "h1")
    env.click("habr", "h1", "d1")
    (doc,) = env.docs.documents
    assert doc.name == "OOO_Primer_Cover_Letter.docx" and "Test Candidate" not in _docx_text(doc.data)


@pytest.mark.parametrize("name,company,expected", [
    ("Test Candidate", "Acme, Inc.", "Test_Candidate_Acme_Inc_Cover_Letter.pdf"),
    ("Тест Кандидат", "Яндекс", "Test_Kandidat_Yandeks_Cover_Letter.pdf"),
    (None, "../../etc/passwd", "etc_passwd_Cover_Letter.pdf"),
    ("", None, "Cover_Letter.pdf"),
])
def test_safe_filenames(name, company, expected):
    assert cover_letter_filename(name, company, "pdf") == expected


@needs_font
def test_document_renderers_handle_both_languages():
    created = datetime(2026, 12, 4, tzinfo=timezone.utc)
    for language, text, date in (("ru", "Здравствуйте! Мой стек — Java и Spring Boot.", "4 декабря 2026 г."),
                                 ("en", "Hello! My stack is Java and Spring Boot.", "4 December 2026")):
        letter = StoredCoverLetter(text=text, language=language, title="T", company=None, created_at=created)
        pdf_text = " ".join(pypdf.PdfReader(io.BytesIO(documents.render_cover_letter_pdf_bytes(letter)))
                            .pages[0].extract_text().split())
        assert text in pdf_text and date in pdf_text
        assert text in _docx_text(documents.render_cover_letter_docx_bytes(letter))


def test_stored_letters_are_included_in_the_daily_backup(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("requires bash")
    app = tmp_path / "app"
    (app / "data" / "habr").mkdir(parents=True)  # production always has discovery state to archive
    (app / ".venv" / "bin").mkdir(parents=True)
    (app / ".venv" / "bin" / "python").symlink_to(sys.executable)
    storage = TelegramDeliveryStorage(db_path=app / "data" / "jobs.db")
    storage.save_standalone_cover_letter(source="habr", external_id="h1", title="T", company="C", profile_id="p",
                                         language="ru", cover_letter="Здравствуйте! Синтетическое письмо.")
    result = subprocess.run(["bash", str(REPO / "deploy" / "bin" / "backup-state.sh")], capture_output=True,
                            text=True, env={**os.environ, "JOB_APPLIER_APP": str(app)}, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    (archive,) = (app / "data" / "backups").glob("job-applier-state-*.tgz")
    with tarfile.open(archive) as tar:
        tar.extract("jobs.db", tmp_path / "restore", filter="data")
    with sqlite3.connect(tmp_path / "restore" / "jobs.db") as conn:
        assert conn.execute("select cover_letter from standalone_cover_letters").fetchall() == [
            ("Здравствуйте! Синтетическое письмо.",)]
