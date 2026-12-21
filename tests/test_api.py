import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.samples import make_docx, make_pdf, make_xlsx, mixed_files


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:  # runs lifespan -> starts the worker pool
        yield c


def post(client, files, key, **extra):
    return client.post(
        "/extract",
        files=[("files", (name, data)) for name, data in files],
        data={"key": key, **extra},
    )


def values(result, key):
    return [m["value"] for m in result["matches"][key]]


def by_name(body):
    return {r["file"]: r for r in body["results"]}


def test_home_page_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert 'id="drop"' in r.text and "/extract" in r.text
    assert 'id="types"' in r.text  # count-by-type labels for mixed selections


@pytest.mark.parametrize("path", ["/favicon.svg", "/favicon.ico"])
def test_favicon_served(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert r.text.lstrip().startswith("<svg")


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_json_nested_and_lists(client):
    doc = {"name": "top", "items": [{"name": "a"}, {"name": "b", "child": {"name": "c"}}]}
    r = post(client, [("d.json", json.dumps(doc).encode())], "name").json()
    res = r["results"][0]
    assert values(res, "name") == ["top", "a", "b", "c"]
    assert res["matches"]["name"][2]["location"] == "$.items[1].name"


def test_key_normalisation(client):
    doc = {"First_Name": "Ann", "first-name": "Bob", "firstName": "Cy"}
    r = post(client, [("d.json", json.dumps(doc).encode())], "first name").json()
    assert values(r["results"][0], "first name") == ["Ann", "Bob", "Cy"]


def test_json_object_value_returned(client):
    doc = {"address": {"city": "Pune", "zip": "411001"}}
    r = post(client, [("d.json", json.dumps(doc).encode())], "address").json()
    assert values(r["results"][0], "address") == [{"city": "Pune", "zip": "411001"}]


def test_jsonl(client):
    data = b'{"id": 1}\n{"id": 2}\n'
    r = post(client, [("d.jsonl", data)], "id").json()
    assert values(r["results"][0], "id") == [1, 2]


def test_text_separators_and_no_substring(client):
    txt = (
        "Name: Alice\n"
        "username: should_not_match\n"
        "name = Bob\n"
        "  - name -> Carol\n"
        "Age: 30    City: Delhi\n"
    )
    r = post(client, [("a.txt", txt.encode())], "name,city").json()
    res = r["results"][0]
    assert values(res, "name") == ["Alice", "Bob", "Carol"]
    assert values(res, "city") == ["Delhi"]
    assert res["matches"]["name"][1]["location"] == "line 3"


def test_inline_value_stops_before_next_key(client):
    r = post(client, [("a.txt", b"Age: 30    City: Delhi\n")], "age").json()
    assert values(r["results"][0], "age") == ["30"]


def test_csv_column_and_key_value_rows(client):
    cols = b"id,email\n1,a@x.com\n2,b@x.com\n"
    kv = b"field,value\nemail,c@x.com\n"
    body = post(client, [("cols.csv", cols), ("kv.csv", kv)], "email").json()
    res = by_name(body)
    assert values(res["cols.csv"], "email") == ["a@x.com", "b@x.com"]
    assert values(res["kv.csv"], "email") == ["c@x.com"]


def test_yaml_toml_xml(client):
    files = [
        ("c.yaml", b"db:\n  host: localhost\n  port: 5432\n"),
        ("c.toml", b"[db]\nhost = 'tomlhost'\n"),
        ("c.xml", b'<cfg><db host="attrhost"><host>xmlhost</host></db></cfg>'),
    ]
    res = by_name(post(client, files, "host").json())
    assert values(res["c.yaml"], "host") == ["localhost"]
    assert values(res["c.toml"], "host") == ["tomlhost"]
    assert sorted(values(res["c.xml"], "host")) == ["attrhost", "xmlhost"]


def test_pdf(client):
    pdf = make_pdf(["Invoice Number: INV-42", "Total: 99.50"])
    r = post(client, [("inv.pdf", pdf)], "invoice number,total").json()
    res = r["results"][0]
    assert res["error"] is None
    assert values(res, "invoice number") == ["INV-42"]
    assert values(res, "total") == ["99.50"]
    assert res["matches"]["total"][0]["location"].startswith("page 1")


def test_docx_paragraphs_and_tables(client):
    data = make_docx(["Customer: Acme"], table=[["Customer", "Globex"]])
    r = post(client, [("d.docx", data)], "customer").json()
    assert values(r["results"][0], "customer") == ["Acme", "Globex"]


def test_xlsx(client):
    data = make_xlsx([["id", "price"], [1, 10.5], [2, 20]])
    r = post(client, [("p.xlsx", data)], "price").json()
    assert values(r["results"][0], "price") == [10.5, 20]


def test_html(client):
    html = b"<html><body><script>name: no</script><table><tr><td>Name</td><td>Zed</td></tr></table></body></html>"
    r = post(client, [("p.html", html)], "name").json()
    assert values(r["results"][0], "name") == ["Zed"]


def test_mixed_types_in_one_request(client):
    files = [
        ("invoice.pdf", make_pdf(["Email: pdf@example.com"])),
        ("customer.json", json.dumps({"customer": {"email": "json@example.com"}}).encode()),
        ("notes.txt", b"Some notes\nEmail: txt@example.com\n"),
        ("people.csv", b"name,email\nAnn,csv@example.com\n"),
        ("sheet.xlsx", make_xlsx([["email"], ["xlsx@example.com"]])),
        ("letter.docx", make_docx(["Email: docx@example.com"])),
    ]
    body = post(client, files, "email").json()
    assert body["summary"]["total_files"] == 6
    assert body["summary"]["files_with_matches"] == 6
    assert body["summary"]["files_with_errors"] == 0
    got = {r["file"]: (r["type"], values(r, "email")) for r in body["results"]}
    assert got == {
        "invoice.pdf": ("pdf", ["pdf@example.com"]),
        "customer.json": ("json", ["json@example.com"]),
        "notes.txt": ("txt", ["txt@example.com"]),
        "people.csv": ("csv", ["csv@example.com"]),
        "sheet.xlsx": ("xlsx", ["xlsx@example.com"]),
        "letter.docx": ("docx", ["docx@example.com"]),
    }


def test_unknown_extension_sniffed(client):
    files = [("noext", b'{"k": "json-sniffed"}'), ("data.bin", make_pdf(["k: pdf-sniffed"]))]
    res = by_name(post(client, files, "k").json())
    assert values(res["noext"], "k") == ["json-sniffed"]
    assert values(res["data.bin"], "k") == ["pdf-sniffed"]
    assert res["data.bin"]["type"] == "pdf"


def test_bad_files_do_not_break_request(client):
    files = [("broken.pdf", b"%PDF-1.4 garbage"), ("blob.bin", b"\x00\x01\x02" * 100), ("ok.txt", b"k: v")]
    body = post(client, files, "k").json()
    res = by_name(body)
    assert res["broken.pdf"]["error"]
    assert res["blob.bin"]["error"] == "ValueError: unsupported binary file"
    assert values(res["ok.txt"], "k") == ["v"]
    assert body["summary"]["files_with_errors"] == 2


def test_include_empty_false(client):
    files = [("a.txt", b"k: 1"), ("b.txt", b"nothing here")]
    body = post(client, files, "k", include_empty="false").json()
    assert [r["file"] for r in body["results"]] == ["a.txt"]
    assert body["summary"]["total_files"] == 2


def test_empty_key_rejected(client):
    assert post(client, [("a.txt", b"k: 1")], " , ").status_code == 400


def test_1000_files_ok_and_order_kept(client):
    files = mixed_files(1000)
    body = post(client, files, "email").json()
    assert body["summary"]["total_files"] == 1000
    assert body["summary"]["files_with_errors"] == 0
    assert body["summary"]["files_with_matches"] == 1000
    for i, r in enumerate(body["results"]):
        assert r["file"] == files[i][0]
        assert values(r, "email") == [f"user{i}@example.com"]


def test_more_than_1000_files_rejected(client):
    files = [(f"f{i}.txt", b"k: v") for i in range(1001)]
    assert post(client, files, "k").status_code in (400, 413)
