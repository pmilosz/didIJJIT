from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from didijjit import config, db, history, jjit


def test_company_key_ignores_legal_forms_and_case():
    assert db.company_key("emagine Polska") == db.company_key("Emagine sp. z o.o.")
    assert db.company_key("ORLEN S.A.") == db.company_key("Orlen")
    assert db.company_key("Łódź Soft") == "lodzsoft"


def test_parse_offer_title():
    assert history.parse_offer_title("https://justjoin.it/job-offer/x", "Senior Python AI Engineer - Globex") == (
        "Senior Python AI Engineer", "Globex")
    assert history.parse_offer_title("https://www.linkedin.com/jobs/view/1", "PHP Developer | Initech | LinkedIn") == (
        "PHP Developer", "Initech")


def test_candidates_group_form_and_thank_you_with_offer_context():
    t0 = datetime(2026, 10, 22, 15, 40, tzinfo=timezone.utc)
    visits = [
        (t0, "https://justjoin.it/job-offer/umbrella-product-developer-warszawa-pm", "Product Developer - Umbrella"),
        (t0 + timedelta(minutes=2), "https://form.erecruiter.pl/form/abc", "Formularz aplikacyjny - Product Developer"),
        (t0 + timedelta(minutes=4), "https://form.erecruiter.pl/form/abc/thank-you", "Formularz"),
        (t0 + timedelta(minutes=10), "https://justjoin.it/job-offer/inna-oferta-gdansk-ai", "AI Engineer - Inna"),
    ]
    found = history.find_candidates(visits, now=t0 + timedelta(days=1))
    assert [c["kind"] for c in found] == ["wyslana", "obejrzana"]
    assert found[0]["company"] == "Umbrella" and found[0]["title"] == "Product Developer"
    assert found[1]["company"] == "Inna"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "t.db")
    from didijjit import app as app_module
    offers = [{
        "guid": "g1", "slug": "globex-senior-python-ai-engineer-gdynia-ai", "title": "Senior Python AI Engineer",
        "company": "Globex", "city": "Gdynia", "workplace": "hybrid", "experience": "senior", "category": "ai",
        "salary": "", "apply_url": "", "published_at": "2026-10-27T10:00:00Z",
    }, {
        "guid": "g2", "slug": "globex-ml-engineer-gdynia-ai", "title": "ML Engineer", "company": "Globex sp. z o.o.",
        "city": "Gdynia", "workplace": "remote", "experience": "mid", "category": "ai", "salary": "",
        "apply_url": "", "published_at": "2026-10-27T11:00:00Z",
    }]
    monkeypatch.setattr(app_module.jjit, "fetch_all", lambda cfg: offers)
    # zamiast dawnego wpisu startowego: aplikacja dodana ręcznie przed pierwszym odświeżeniem
    with TestClient(app_module.app) as c:
        c.post("/api/applications", json={
            "company": "Globex", "title": "Senior Python AI Engineer", "applied_at": "2026-10-27",
            "url": "https://justjoin.it/job-offer/globex-senior-python-ai-engineer-gdynia-ai",
        })
    with TestClient(app_module.app) as c:
        yield c


def test_refresh_links_seed_application_and_warns_about_company(client):
    assert client.post("/api/refresh").json() == {"fetched": 2, "added": 2}
    rows = {o["guid"]: o for o in client.get("/api/offers?view=aktywne").json()["offers"]}
    assert rows["g1"]["status"] == "aplikowalem"
    assert rows["g2"]["status"] == "nowa" and rows["g2"]["fresh"]
    assert rows["g2"]["company_history"][0]["title"] == "Senior Python AI Engineer"
    # drugie odświeżenie nie dodaje niczego nowego
    assert client.post("/api/refresh").json()["added"] == 0
    assert not client.get("/api/offers?view=nowe").json()["offers"][0]["fresh"]


def test_status_applied_creates_and_undo_removes_application(client):
    client.post("/api/refresh")
    client.post("/api/offers/g2/status", json={"status": "aplikowalem", "applied_at": "2026-10-28"})
    apps = client.get("/api/applications").json()
    assert any(a["offer_guid"] == "g2" and a["applied_at"] == "2026-10-28" for a in apps)
    client.post("/api/offers/g2/status", json={"status": "nie_interesuje"})
    assert not any(a["offer_guid"] == "g2" for a in client.get("/api/applications").json())


def test_history_import_adds_application_and_hides_dismissed(client, monkeypatch):
    monkeypatch.setattr(history, "history_files", lambda browsers, extra: [("brave", "x")])
    monkeypatch.setattr(history, "scan", lambda files: [
        {"key": "k1", "kind": "wyslana", "date": "2026-10-13", "title": "Mid AI Engineer", "company": "Hooli",
         "url": "https://justjoin.it/job-offer/hooli", "evidence": []},
        {"key": "k2", "kind": "obejrzana", "date": "2026-10-13", "title": "X", "company": "Y",
         "url": "https://justjoin.it/job-offer/y", "evidence": []},
    ])
    assert len(client.get("/api/history/candidates").json()["items"]) == 2
    client.post("/api/history/import", json={
        "items": [{"company": "Hooli", "title": "Mid AI Engineer", "url": "https://justjoin.it/job-offer/hooli",
                   "applied_at": "2026-10-13", "history_key": "k1"}],
        "dismiss": ["k2"],
    })
    assert client.get("/api/history/candidates").json()["items"] == []
    assert any(a["source"] == "historia" for a in client.get("/api/applications").json())


def test_late_thank_you_joins_earlier_form_and_other_thank_yous_are_ignored():
    t0 = datetime(2026, 10, 5, 19, 30, tzinfo=timezone.utc)
    visits = [
        (t0, "https://www.linkedin.com/jobs/view/4472728212/", "PHP Developer | Initech | LinkedIn"),
        (t0 + timedelta(minutes=5), "https://initech.traffit.com/public/form/a/51248c?source=linkedin.com", "PHP Developer"),
        (t0 + timedelta(days=6), "https://zrzutka.pl/vh644d/thank-you/01a0", "Dziękuję za Twoją wpłatę!"),
        (t0 + timedelta(days=8), "https://initech.traffit.com/public/form/thankyou/133", "Traffit"),
    ]
    found = history.find_candidates(visits, now=t0 + timedelta(days=9))
    assert len(found) == 1
    assert found[0]["kind"] == "wyslana" and found[0]["company"] == "Initech"
    assert found[0]["date"] == "2026-10-13"


def test_salary_uses_per_unit_rate():
    raw = [{"from": 15960, "fromPerUnit": 95, "to": 20160, "toPerUnit": 120, "currency": "PLN",
            "currencySource": "original", "type": "b2b", "unit": "Hour"}]
    assert jjit._salary(raw) == "95–120 PLN/h B2B"


def _raw(**kw):
    base = {"guid": "x", "slug": "x", "title": "Python Developer", "companyName": "Acme", "experienceLevel": "mid",
            "locations": [{"latitude": 54.35, "longitude": 18.65}]}
    return {**base, **kw}


def test_filters_from_config():
    cfg = config.Config(only_poland=True, experience=["mid", "senior"], exclude_keywords=["intern"],
                        exclude_companies=["Bad Corp sp. z o.o."])
    assert jjit.matches(_raw(), cfg)
    assert not jjit.matches(_raw(locations=[{"latitude": 34.05, "longitude": -118.24}]), cfg)  # Los Angeles
    assert jjit.matches(_raw(locations=[{"latitude": 40.4, "longitude": -3.7}, {"latitude": 52.2, "longitude": 21.0}]), cfg)
    assert not jjit.matches(_raw(experienceLevel="junior"), cfg)
    assert not jjit.matches(_raw(title="Python Intern"), cfg)
    assert not jjit.matches(_raw(companyName="Bad Corp"), cfg)
    assert not jjit.matches(_raw(), config.Config(include_keywords=["php"]))


def test_config_example_loads():
    cfg = config.load(config.EXAMPLE_PATH)
    assert cfg.categories == ["ai", "php", "python"] and cfg.only_poland and cfg.port == 8765
    assert [q for q in jjit.queries(cfg)] == [{"city": "trojmiasto"}, {"isRemote": "true"}]


def test_lookup_and_apply_from_extension(client):
    client.post("/api/refresh")
    url = "https://justjoin.it/job-offer/globex-ml-engineer-gdynia-ai"
    d = client.get("/api/lookup", params={"url": url}).json()
    assert d["offer"]["status"] == "nowa" and d["applied_here"] is None
    assert d["company_history"][0]["company"] == "Globex"
    client.post("/api/applied-from-page", json={"url": url, "company": "Globex", "title": "ML Engineer"})
    assert client.get("/api/lookup", params={"url": url}).json()["applied_here"]
    # oferta spoza bazy: wpis po nazwie firmy
    other = "https://justjoin.it/job-offer/nowa-firma-dev"
    client.post("/api/applied-from-page", json={"url": other, "company": "Nowa Firma", "title": "Dev"})
    assert client.get("/api/lookup", params={"url": other, "company": "Nowa Firma"}).json()["applied_here"]



def test_queued_save_from_extension_keeps_click_date_and_no_duplicates(client):
    """Wtyczka dosyła zapis z kolejki (program był wyłączony): data kliknięcia, bez duplikatów."""
    client.post("/api/refresh")
    url = "https://justjoin.it/job-offer/globex-ml-engineer-gdynia-ai"
    client.post("/api/applied-from-page", json={"url": url, "company": "Globex", "applied_at": "2026-11-17"})
    assert client.get("/api/lookup", params={"url": url}).json()["applied_here"]["applied_at"] == "2026-11-17"
    other = "https://justjoin.it/job-offer/silent-eight-ai-solutions-consultant-warszawa-ai"
    body = {"url": other, "company": "SILENT EIGHT", "title": "AI Solutions Consultant", "applied_at": "2026-11-17"}
    client.post("/api/applied-from-page", json=body)
    client.post("/api/applied-from-page", json=body)  # ponowne wysłanie z kolejki
    rows = [a for a in client.get("/api/applications").json() if a["company"] == "SILENT EIGHT"]
    assert len(rows) == 1 and rows[0]["applied_at"] == "2026-11-17"

def test_refresh_drops_untouched_offers_that_disappear(client, monkeypatch):
    from didijjit import app as app_module
    client.post("/api/refresh")
    client.post("/api/offers/g2/note", json={"note": "ciekawa"})
    monkeypatch.setattr(app_module.jjit, "fetch_all", lambda cfg: [{
        "guid": "g3", "slug": "s3", "title": "T", "company": "C", "city": "", "workplace": "", "experience": "",
        "category": "", "salary": "", "apply_url": "", "published_at": "",
    }])
    client.post("/api/refresh")
    guids = {o["guid"] for o in client.get("/api/offers?view=wygasle").json()["offers"]}
    assert guids == {"g1", "g2"}  # g1 ma aplikację, g2 notatkę; nietknięte by zniknęły


def test_lookup_treats_same_title_in_other_category_as_this_offer(client):
    client.post("/api/refresh")
    from didijjit import db as dbm
    with dbm.session() as conn:
        conn.execute("update offers set title = 'Senior Python AI Engineer' where guid = 'g2'")
    d = client.get("/api/lookup", params={"url": "https://justjoin.it/job-offer/globex-ml-engineer-gdynia-ai"}).json()
    assert d["applied_here"]["title"] == "Senior Python AI Engineer"


def test_radius_uses_whole_country_query_and_distance():
    cfg = config.Config(cities=["trojmiasto"], radius_km=40, remote=False)
    assert jjit.queries(cfg) == [{}]
    assert jjit.near(_raw(locations=[{"latitude": 54.60, "longitude": 18.23}]), cfg)  # Wejherowo, ok. 30 km
    assert not jjit.near(_raw(locations=[{"latitude": 54.16, "longitude": 19.40}]), cfg)  # Elbląg, ok. 60 km
    assert jjit.queries(config.Config(cities=["trojmiasto"], radius_km=0)) == [{"city": "trojmiasto"}, {"isRemote": "true"}]


def test_validate_rejects_typos():
    with pytest.raises(ValueError, match="pyhton"):
        jjit.validate(config.Config(categories=["pyhton"]))
    with pytest.raises(ValueError, match="gdanks"):
        jjit.validate(config.Config(cities=["gdanks"]))
    jjit.validate(config.load(config.EXAMPLE_PATH))


def test_example_lists_every_category_and_city():
    from didijjit.places import CATEGORIES, CITIES
    text = config.EXAMPLE_PATH.read_text(encoding="utf-8")
    assert all(f'"{c}",' in text for c in CATEGORIES)
    assert all(f'"{c}",' in text for c in CITIES)


def test_category_filter_and_sort(client):
    client.post("/api/refresh")
    d = client.get("/api/offers", params={"view": "aktywne", "category": "ai", "sort": "firma"}).json()
    assert d["categories"] == {"ai": 2} and len(d["offers"]) == 2
    assert client.get("/api/offers", params={"view": "aktywne", "category": "php"}).json()["offers"] == []
    assert client.get("/api/offers", params={"sort": "drop table"}).status_code == 400


def test_settings_roundtrip_keeps_commented_template(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.toml")
    body = {"categories": ["java", "go"], "cities": ["krakow"], "radius_km": 25, "remote": False, "only_poland": True,
            "experience": ["senior"], "include_keywords": ["backend", " "], "exclude_keywords": ["intern"],
            "exclude_companies": ['Firma "X"'], "port": 8765}
    assert client.post("/api/settings", json=body).json()["restart_needed"] is False
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert '  # "python",' in text and '  "java",' in text
    cfg = config.load(tmp_path / "config.toml")
    assert set(cfg.categories) == {"java", "go"}
    assert cfg.cities == ["krakow"] and cfg.radius_km == 25 and not cfg.remote
    assert cfg.include_keywords == ["backend"] and cfg.exclude_companies == ['Firma "X"']
    assert client.get("/api/settings").json()["config"]["experience"] == ["senior"]
    bad = client.post("/api/settings", json={**body, "categories": ["pyhton"]})
    assert bad.status_code == 400 and "pyhton" in bad.json()["detail"]


def test_example_config_is_rendered_from_defaults():
    assert config.EXAMPLE_PATH.read_text(encoding="utf-8") == config.render(config.Config())


def test_extension_zip_download(client):
    import io, zipfile
    r = client.get("/didIJJIT-extension.zip")
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "didIJJIT-extension/manifest.json" in names and "didIJJIT-extension/detect.js" in names


def test_toggle_category_updates_config(client, tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    monkeypatch.setattr(config, "CONFIG_PATH", path)
    config.save(config.Config(categories=["python"]), path)
    assert client.post("/api/categories/toggle", json={"category": "java"}).json() == {
        "categories": ["java", "python"], "enabled": True}
    assert client.post("/api/categories/toggle", json={"category": "java"}).json()["enabled"] is False
    assert config.load(path).categories == ["python"]
    assert client.post("/api/categories/toggle", json={"category": "python"}).status_code == 400  # ostatnia
    assert client.post("/api/categories/toggle", json={"category": "pyhton"}).status_code == 400


def test_hide_applied_companies(client):
    client.post("/api/refresh")
    # obie oferty są z Globexu, a do Globexu już aplikowano
    d = client.get("/api/offers", params={"view": "aktywne", "hide_applied": "true"}).json()
    assert d["offers"] == [] and d["categories"] == {}
    app_id = client.get("/api/applications").json()[0]["id"]
    client.delete(f"/api/applications/{app_id}")
    d = client.get("/api/offers", params={"view": "aktywne", "hide_applied": "true"}).json()
    assert {o["guid"] for o in d["offers"]} == {"g1", "g2"}


# ===== pracuj.pl =====

PRACUJ_URL = "https://www.pracuj.pl/praca/python-ai-engineer-gdansk,oferta,1004321987"


def _pracuj_offer(**kw):
    return {"url": PRACUJ_URL + "?s=abc", "title": "Python AI Engineer (K/M)", "company": "GLOBEX Sp. z o.o.",
            "city": "Gdańsk", **kw}


def test_old_database_is_migrated_without_losing_data(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    old = sqlite3.connect(path)
    # schemat sprzed wersji 1.4 (bez source/url) z jedną ofertą i statusem
    old.executescript("""
        create table offers (guid text primary key, slug text not null, title text not null, company text not null,
          company_key text not null, city text, workplace text, experience text, category text, salary text,
          apply_url text, published_at text, first_seen_at text not null, first_seen_refresh integer,
          last_seen_at text not null, last_seen_refresh integer, active integer not null default 1,
          status text not null default 'nowa', status_at text, note text not null default '');
        insert into offers (guid, slug, title, company, company_key, first_seen_at, last_seen_at, status, note)
          values ('g1', 'acme-dev', 'Dev', 'Acme', 'acme', '2026-10-01', '2026-10-01', 'przejrzana', 'fajna');
    """)
    old.commit(); old.close()
    db.init()
    with db.session() as conn:
        row = dict(conn.execute("select * from offers").fetchone())
        assert conn.execute("select count(*) from pracuj_searches").fetchone()[0] == 0
    assert row["source"] == "jjit" and row["status"] == "przejrzana" and row["note"] == "fajna" and row["url"] == ""


def test_pracuj_offers_survive_jjit_refresh_and_warn_about_same_position(client):
    client.post("/api/refresh")
    r = client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer(), _pracuj_offer(url="https://x.pl/zle")]}).json()
    assert r == {"received": 2, "added": 1}
    # ponowne przesłanie tej samej oferty jej nie dubluje
    assert client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer()]}).json()["added"] == 0
    client.post("/api/refresh")
    rows = {o["guid"]: o for o in client.get("/api/offers?view=aktywne").json()["offers"]}
    p = rows["pracuj:1004321987"]
    assert p["source"] == "pracuj" and p["url"] == PRACUJ_URL and p["fresh"] and p["category"] == "python"
    # do Globexu aplikowano przez justjoin.it na „Senior Python AI Engineer” — to samo stanowisko
    assert p["company_history"][0]["same_title"]
    assert rows["g2"]["company_history"][0]["same_title"] is False
    assert client.get("/api/offers", params={"view": "aktywne", "hide_applied": "true"}).json()["offers"] == []


def test_pracuj_offers_respect_exclusions(client, tmp_path, monkeypatch):
    from didijjit import app as app_module
    cfg = app_module.config.load()
    cfg.exclude_keywords = ["ai engineer"]
    monkeypatch.setattr(app_module.config, "load", lambda: cfg)
    assert client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer()]}).json()["added"] == 0


def test_lookup_and_apply_on_pracuj_offer(client):
    client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer(title="Data Engineer")]})
    d = client.get("/api/lookup", params={"url": PRACUJ_URL + "#apply"}).json()
    assert d["offer"]["guid"] == "pracuj:1004321987" and d["applied_here"] is None
    assert d["company_history"][0]["title"] == "Senior Python AI Engineer"
    assert client.post("/api/applied-from-page", json={"url": PRACUJ_URL, "company": "Globex"}).json()["ok"]
    d = client.get("/api/lookup", params={"url": PRACUJ_URL}).json()
    assert d["applied_here"]["url"] == PRACUJ_URL and d["offer"]["status"] == "aplikowalem"


def test_pracuj_applications_import_skips_duplicates_and_links_offer(client):
    client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer(title="Data Engineer")]})
    items = [
        {"company": "Globex", "title": "Data Engineer", "url": PRACUJ_URL, "applied_at": "2026-11-02"},
        {"company": "Initech S.A.", "title": "Backend Developer", "url": ""},
    ]
    assert client.post("/api/pracuj/applications", json={"items": items}).json() == {"received": 2, "added": 2}
    assert client.post("/api/pracuj/applications", json={"items": items}).json()["added"] == 0
    apps = {a["title"]: a for a in client.get("/api/applications").json()}
    assert apps["Data Engineer"]["offer_guid"] == "pracuj:1004321987" and apps["Data Engineer"]["source"] == "pracuj"
    assert "data nieznana" in apps["Backend Developer"]["note"]
    assert client.post("/api/companies/applied", json={"companies": ["INITECH", "Nowa Firma"]}).json() == {
        "INITECH": apps["Backend Developer"]["applied_at"]}


def test_pracuj_search_urls():
    from didijjit import pracuj
    a = pracuj.search_key("https://it.pracuj.pl/praca/gdansk;wp?rd=30&its=backend&pn=3&utm_source=x")
    assert a == "https://it.pracuj.pl/praca?its=backend&rd=30&wp=gdansk"
    assert pracuj.search_key(PRACUJ_URL) == "" and pracuj.search_key("https://justjoin.it/praca?x=1") == ""
    assert pracuj.search_key("https://www.pracuj.pl/") == "" and pracuj.search_key("https://www.pracuj.pl/praca") == ""
    # ten sam filtr zapisany w ścieżce i w parametrach, w różnych serwisach pracuj.pl
    assert pracuj.same_search("https://inzynieria.pracuj.pl/praca/php;kw/gdynia;wp?rd=30&pn=2",
                              "https://www.pracuj.pl/praca?kw=php&rd=30&wp=Gdynia")
    assert not pracuj.same_search("https://www.pracuj.pl/praca?kw=php", "https://www.pracuj.pl/praca?kw=php&rd=30")
    assert pracuj.offer_id("https://www.pracuj.pl/praca/a,oferta,123?x") == "123"


def test_pracuj_saved_searches(client):
    url = "https://it.pracuj.pl/praca?its=backend&pn=2"
    r = client.post("/api/pracuj/searches", json={"searches": [{"url": url, "name": "Backend"}, {"url": "https://x.pl"}]})
    assert r.json() == {"added": 1}
    assert client.post("/api/pracuj/searches", json={"searches": [{"url": "https://x.pl"}]}).status_code == 400
    assert client.get("/api/pracuj/search-known", params={"url": "https://it.pracuj.pl/praca?its=backend"}).json()["known"]
    client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer()], "search_url": url})
    s = client.get("/api/pracuj/searches").json()[0]
    assert s["name"] == "Backend" and s["last_count"] == 1 and s["last_visit_at"]
    client.post("/api/pracuj/searches/delete", json={"url": s["url"]})
    assert client.get("/api/pracuj/searches").json() == []


def test_pracuj_auto_import_of_saved_searches(client):
    alerts = {"searches": [{"url": "https://inzynieria.pracuj.pl/praca?kw=php&rd=30&wp=Gdynia", "name": "php - Gdynia + 30 km"}],
              "auto": True}
    assert client.post("/api/pracuj/searches", json=alerts).json() == {"added": 1}
    s = client.get("/api/pracuj/searches").json()[0]
    assert s["url"] == "https://www.pracuj.pl/praca?kw=php&rd=30&wp=gdynia"
    # strona wyników w zapisie „ścieżkowym” to to samo wyszukiwanie
    assert client.get("/api/pracuj/search-known", params={"url": "https://www.pracuj.pl/praca/php;kw/gdynia;wp?rd=30"}).json()["known"]
    # usunięte w programie nie wraca przy kolejnym automatycznym imporcie, ale można je dodać ręcznie
    client.post("/api/pracuj/searches/delete", json={"url": s["url"]})
    assert client.post("/api/pracuj/searches", json=alerts).json() == {"added": 0}
    assert client.get("/api/pracuj/searches").json() == []
    assert client.post("/api/pracuj/searches", json={"searches": alerts["searches"]}).json() == {"added": 1}


def test_applied_view_includes_applications_without_offer(client):
    client.post("/api/refresh")
    client.post("/api/applied-from-page", json={"url": PRACUJ_URL, "company": "Initech", "title": "Tester"})
    d = client.get("/api/offers", params={"view": "aplikowalem"}).json()
    assert [o["guid"] for o in d["offers"]] == ["g1"] and [a["company"] for a in d["unlinked"]] == ["Initech"]
    assert client.get("/api/summary").json()["counts"]["aplikowalem"] == 2
    assert client.get("/api/offers", params={"view": "aplikowalem", "q": "globex"}).json()["unlinked"] == []
    assert client.get("/api/offers", params={"view": "aktywne"}).json()["unlinked"] == []


def test_pracuj_multi_value_filters_are_the_same_search():
    from didijjit import pracuj
    assert pracuj.same_search("https://www.pracuj.pl/praca/php;kw?tc=0&wm=home-office%2Chybrid&ws=0",
                              "https://www.pracuj.pl/praca?kw=php&tc=0&wm=home-office&wm=hybrid&ws=0")
    assert pracuj.same_search("https://www.pracuj.pl/praca/ai;kw/it%20-%20rozw%C3%B3j;cc,5016/e-commerce;cc,5013?rd=30",
                              "https://www.pracuj.pl/praca?cc=5013&cc=5016&kw=ai&rd=30")


def test_pracuj_offer_category_from_search_then_title(client):
    php = "https://www.pracuj.pl/praca/php;kw/gdynia;wp?rd=30"
    client.post("/api/pracuj/offers", json={"offers": [_pracuj_offer(title="Fullstack Developer (React)")], "search_url": php})
    rows = client.get("/api/offers", params={"view": "aktywne", "category": "php"}).json()["offers"]
    assert [o["guid"] for o in rows] == ["pracuj:1004321987"]
    # bez słowa kluczowego w wyszukiwaniu decyduje nazwa stanowiska, a gdy nic nie pasuje — „Inne”
    from didijjit import pracuj
    assert pracuj.category("JavaScript Developer") == "javascript" and pracuj.category("Java Developer") == "java"
    assert pracuj.category("Specjalista ds. GIS") == "other"


def test_bumped_offer_keeps_first_publication_date(client, monkeypatch):
    """Firma „odświeża” ogłoszenie: publishedAt dostaje dzisiejszą datę, a to nadal ta sama, stara oferta."""
    raw = {"guid": "g9", "slug": "s9", "title": "Dyrektor ds. IT", "companyName": "Mielewczyk",
           "publishedAt": "2026-12-09T09:00:00Z", "lastPublishedAt": "2026-11-20T09:00:00Z"}
    assert jjit.normalize(raw)["published_at"] == "2026-11-20T09:00:00Z"
    from didijjit import app as app_module
    offer = {"guid": "g9", "slug": "s9", "title": "T", "company": "C", "city": "", "workplace": "", "experience": "",
             "category": "", "salary": "", "apply_url": "", "published_at": "2026-12-08T09:00:00Z"}
    monkeypatch.setattr(app_module.jjit, "fetch_all", lambda cfg: [offer])
    client.post("/api/refresh")
    offer["published_at"] = "2026-12-09T09:00:00Z"  # podbita następnego dnia
    assert client.post("/api/refresh").json()["added"] == 0
    o = next(o for o in client.get("/api/offers?view=aktywne").json()["offers"] if o["guid"] == "g9")
    assert o["published_at"] == "2026-12-08T09:00:00Z"


def test_offer_hidden_by_settings_change_does_not_return_as_new(client, monkeypatch):
    from didijjit import app as app_module
    client.post("/api/refresh")
    other = [{"guid": "g3", "slug": "s3", "title": "T", "company": "C", "city": "", "workplace": "", "experience": "",
              "category": "", "salary": "", "apply_url": "", "published_at": ""}]
    both = app_module.jjit.fetch_all(None) + other
    monkeypatch.setattr(app_module.jjit, "fetch_all", lambda cfg: other)
    client.post("/api/refresh")
    assert "g2" not in {o["guid"] for o in client.get("/api/offers?view=wygasle").json()["offers"]}
    monkeypatch.setattr(app_module.jjit, "fetch_all", lambda cfg: both)
    assert client.post("/api/refresh").json()["added"] == 0
    o = next(o for o in client.get("/api/offers?view=nowe").json()["offers"] if o["guid"] == "g2")
    assert not o["fresh"]
