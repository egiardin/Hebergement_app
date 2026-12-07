"""Tests — Section 3 : Documents PDF."""
from app.security import create_access_token


def _header(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_list_documents_scoped_to_org(client, client_user):
    resp = client.get("/api/documents", headers=_header(client_user))
    assert resp.status_code == 200
    items = resp.json()
    assert {doc["id"] for doc in items} == {1, 2}
    assert all("org_id" not in doc for doc in items)
    assert items[0]["doc_type"] in ("weekly_report", "invoice")


def test_list_documents_filter_by_type(client, client_user):
    resp = client.get("/api/documents?doc_type=invoice", headers=_header(client_user))
    assert resp.status_code == 200
    assert {doc["id"] for doc in resp.json()} == {2}


def test_list_documents_invalid_type(client, client_user):
    resp = client.get("/api/documents?doc_type=inconnu", headers=_header(client_user))
    assert resp.status_code == 400


def test_admin_lists_all_documents(client, admin_user):
    resp = client.get("/api/documents", headers=_header(admin_user))
    assert resp.status_code == 200
    assert {doc["id"] for doc in resp.json()} == {1, 2, 3}


def test_download_own_document(client, client_user, fake_repo, tmp_path):
    pdf = tmp_path / "bilan.pdf"
    pdf.write_bytes(b"%PDF-1.4 contenu-test")
    fake_repo.documents[0]["file_path"] = str(pdf)

    resp = client.get("/api/documents/1/download", headers=_header(client_user))
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.content == b"%PDF-1.4 contenu-test"


def test_download_other_org_forbidden(client, client_user):
    resp = client.get("/api/documents/3/download", headers=_header(client_user))
    assert resp.status_code == 403


def test_download_unknown_document(client, client_user):
    resp = client.get("/api/documents/999/download", headers=_header(client_user))
    assert resp.status_code == 404


def test_download_missing_file_on_disk(client, client_user, fake_repo):
    fake_repo.documents[0]["file_path"] = "/tmp/fichier-inexistant-pierre.pdf"
    resp = client.get("/api/documents/1/download", headers=_header(client_user))
    assert resp.status_code == 404
