"""comic-helper: HTTP service called by n8n (internal API) plus the LAN review UI.

Internal API (header X-Helper-Token), orchestrated by n8n:
    POST /api/scans/claim                 new scans -> in-arbeit
    POST /api/scans/{id}/recognize        render, Claude, proposal -> offen
    POST /api/scans/{id}/fail             -> fehler (error path)
    GET  /api/scans/confirmed             confirmed but not yet in Shopify (retry)
    POST /api/scans/{id}/shopify          create product/variant (idempotent)
    POST /api/scans/{id}/finalize         write S3 metadata, move to aktiv/
    GET  /api/report/daily                numbers for the 7 o'clock mail
    GET  /api/mail-config                 mail recipients for n8n

Review UI (LAN only, optional password): /review/, photo upload: /review/hochladen
"""

from __future__ import annotations

import io
import json
import logging
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus

import anthropic
import boto3
import httpx2
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image

from . import ebay, inhalt, katalog, katalogbild, marktpreis, pdf, pricing, recognition, report, statistik, storage
from .config import Settings, pricing_config, settings
from .shopify import Shopify, ShopifyError, product_handle
from .storage import AKTIV, EINGANG, Store

log = logging.getLogger("comic_helper")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="comic-helper", docs_url=None, redoc_url=None)


@app.middleware("http")
async def no_cache_review_pages(request: Request, call_next):
    """Review pages are computed live (groups, status): never serve them from the browser cache or bfcache."""
    response = await call_next(request)
    if request.url.path.startswith("/review") and response.headers.get("content-type", "").startswith("text/html"):
        response.headers["Cache-Control"] = "no-store"
    return response
_render_slot = threading.Lock()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
# Fonts for the review UI, served locally so the pages make no external requests
app.mount("/review/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")


def _local_time(value: datetime | str | None, fmt: str = "%d.%m.%Y %H:%M") -> str:
    """Render a UTC timestamp (datetime or ISO string) in the shop's local time."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(report.TZ).strftime(fmt)


templates.env.filters["lokalzeit"] = _local_time


def _fmt_seconds(value: float | None) -> str:
    if value is None:
        return "–"
    value = int(round(value))
    return f"{value // 60}:{value % 60:02d} min" if value >= 60 else f"{value} s"


def _fmt_minutes(value: float | None) -> str:
    if value is None:
        return "–"
    sign, value = ("−" if value < 0 else ""), int(round(abs(value)))
    return f"{sign}{value // 60} Std {value % 60} Min" if value >= 60 else f"{sign}{value} Min"


def _fmt_usd(value: float | None) -> str:
    return "–" if value is None else f"{value:.2f} $".replace(".", ",")


def _fmt_eur(value: float | None) -> str:
    return "–" if value is None else f"{value:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


templates.env.filters.update(sekunden=_fmt_seconds, minuten=_fmt_minutes, usd=_fmt_usd, eur=_fmt_eur)


def conditions_of(d: dict) -> list[int]:
    """Conditions of a review decision: one, or the range of a lot (ADR-0012). Older decisions only have zustand."""
    return d.get("zustaende") or [d["zustand"]]


def _lot_info(d: dict) -> str:
    """'Zustand 2' or '20× · Zustand 1–3' for list tiles."""
    if not d.get("zustaende") and d.get("zustand") is None:
        return ""
    text = f"Zustand {pricing.condition_text(conditions_of(d))}"
    return f"{d['anzahl']}× · {text}" if d.get("anzahl", 1) > 1 else text


templates.env.filters["posten"] = _lot_info


# --- dependencies (overridden in tests) ---------------------------------------
@lru_cache
def _s3():
    s = settings()
    return boto3.client("s3", region_name=s.aws_region, endpoint_url=s.s3_endpoint_url,
                        config=Config(retries={"max_attempts": 5, "mode": "standard"},
                                      max_pool_connections=statistik.READERS))


def get_settings() -> Settings:
    return settings()


def get_cfg() -> dict:
    return pricing_config()


@lru_cache
def _catalog(dsn: str, role_arn: str) -> katalog.Catalog:
    return katalog.Catalog(dsn, role_arn)  # one object per DSN keeps the cached series list across requests


def get_katalog(s: Settings = Depends(get_settings)) -> katalog.Catalog | None:
    """Price catalog (ADR-0004 reference data); None without KATALOG_DSN, e.g. in production for now."""
    return _catalog(s.katalog_dsn, s.katalog_role_arn) if s.katalog_dsn else None


def get_store() -> Store:
    return Store(_s3(), settings().s3_bucket)


def get_claude() -> anthropic.Anthropic:
    return anthropic.Anthropic(max_retries=3, timeout=300)


def get_shopify() -> Shopify:
    s = settings()
    return Shopify(s.shopify_shop_domain, s.shopify_admin_token, s.shopify_api_version,
                   s.shopify_location_id, s.shopify_publication_ids,
                   client_id=s.shopify_client_id, client_secret=s.shopify_client_secret)


def require_token(x_helper_token: str = Header(default=""), s: Settings = Depends(get_settings)) -> None:
    if not s.helper_token or not secrets.compare_digest(x_helper_token, s.helper_token):
        raise HTTPException(401, "invalid helper token")


_basic = HTTPBasic(auto_error=False)


def require_reviewer(creds: HTTPBasicCredentials | None = Depends(_basic), s: Settings = Depends(get_settings)) -> None:
    if not s.review_password:
        return
    if creds is None or not secrets.compare_digest(creds.password, s.review_password):
        raise HTTPException(401, "Anmeldung erforderlich", headers={"WWW-Authenticate": 'Basic realm="Comics"'})


def _utc(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check_id(copy_id: str) -> str:
    if not storage.is_copy_id(copy_id):
        raise HTTPException(400, "invalid copy id")
    return copy_id


# --- health ---------------------------------------------------------------------
@app.get("/healthz")
@app.get("/review/healthz")
def healthz():
    return {"ok": True}


# --- ingest + recognition -----------------------------------------------------
@app.post("/api/scans/claim", dependencies=[Depends(require_token)])
def claim(limit: int = 10, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg)):
    _expire(store, cfg)
    return {"ids": store.claim_new(limit)}


@app.post("/api/scans/{copy_id}/recognize", dependencies=[Depends(require_token)])
def recognize(copy_id: str, store: Store = Depends(get_store), s: Settings = Depends(get_settings),
              cfg: dict = Depends(get_cfg), claude: anthropic.Anthropic = Depends(get_claude),
              kat: katalog.Catalog | None = Depends(get_katalog), x_n8n_lauf: str = Header(default="")):
    _check_id(copy_id)
    started = _utc()
    t0 = time.monotonic()
    key = store.pdf_key(EINGANG, copy_id)
    try:
        head = store.head(key)
    except storage.NotFound:
        raise HTTPException(404, "scan not in eingang/")
    tags = store.get_tags(key)
    side_key = store.sidecar_key(EINGANG, copy_id)
    if tags.get("status") in ("offen", "bestaetigt") and store.exists(side_key):
        return _summary(copy_id, store.read_json(side_key), s, already=True)

    run_id = "".join(ch for ch in x_n8n_lauf if ch.isalnum())[:20]
    _step(store, key, "bilder", lauf=run_id or None)
    data = store.get_bytes(key)
    rand = _margin_share(cfg)
    # n8n sends a whole batch at once; rendered pages are large, so render one scan at a time
    # and keep only the small JPEGs while waiting for Claude.
    with _render_slot:
        try:
            pages = pdf.page_count(data)
            if pages != 2:
                raise pdf.PdfError(f"{pages} Seiten statt 2")
            renders = pdf.render_pages(data)[:2]   # kept uncut: a tilted comic is straightened from these
            cut = [pdf.freistellen(im, rand=rand) for im in renders]
        except pdf.PdfError as e:
            raise HTTPException(422, f"PDF: {e}")
        for page, (im, _) in enumerate(cut, 1):
            store.put_bytes(store.image_key(copy_id, page), pdf.to_jpeg(im, pdf.SHOP_MAX_EDGE), "image/jpeg")
        model_images = [pdf.to_jpeg(im, pdf.MODEL_MAX_EDGE) for im, _ in cut]
        sheets = tuple(pdf.drehblatt(im) for im, _ in cut)
        verfahren = [how for _, how in cut]
        del cut

    _step(store, key, "erkennung")
    t_claude = time.monotonic()
    try:
        result, info = recognition.recognize(
            claude, *model_images, model=s.anthropic_model, effort=s.anthropic_effort, zustaende=cfg["zustaende"],
            cfg=cfg, sheets=sheets)
    except recognition.RecognitionError as e:
        raise HTTPException(503 if e.retryable else 502, f"Erkennung: {e}")
    recognition_s = round(time.monotonic() - t_claude, 1)

    proposal = recognition.to_proposal(result, cfg)
    drehungen = [result.cover_drehung, result.rueckseite_drehung]
    verfahren = _cut_by_frames(store, copy_id, verfahren, (result.cover_rahmen, result.rueckseite_rahmen),
                                drehungen, rand, renders)
    del renders
    confidence = recognition.overall_confidence(result)
    ki_status = recognition.classify(confidence, float(cfg["konfidenz_schwelle"]))
    _step(store, key, "preissuche")
    price_usage: dict = {}
    price_hint = katalog.suggest(proposal, cfg, kat)  # catalog first, the paid web search only without a hit
    if price_hint is None and (cfg.get("marktpreis") or {}).get("automatisch", True):
        price_hint = marktpreis.suggest(claude, proposal, cfg, s.anthropic_model, usage_out=price_usage)
    if price_hint is None and proposal["coverpreis"] and pricing.cover_rule_applies(
            proposal["waehrung"], proposal["jahr"], cfg):
        price_hint = {"basis_z1": pricing.base_from_cover_price(proposal["coverpreis"], cfg), "quelle": "coverpreis"}

    if (cfg.get("inhalt") or {}).get("aktiv"):  # written in the recognition call itself (ADR-0010)
        proposal["inhalt"] = inhalt.bereinigen(inhalt.InhaltErgebnis(
            text=result.inhalt_text, quelle=result.inhalt_quelle, sicherheit=result.inhalt_sicherheit), cfg)

    sidecar = {
        "id": copy_id,
        "gescannt_am": _utc(head["LastModified"]),
        "erkannt_am": _utc(),
        "vorschlag": proposal,
        "konfidenz": confidence,
        "ki_status": ki_status,
        "preis_vorschlag": price_hint,
        "preis_suche": _utc() if price_usage.get("attempts") else None,  # only when the web search ran
        "bilder_verfahren": verfahren,
        "bilder_drehung": drehungen,
        "ki_roh": result.model_dump(),
        "ki_info": info,
        "laeufe": _prior_runs(store, side_key) + [{
            "start": started, "zeit": _utc(), "art": "erkennung", "n8n": x_n8n_lauf[:40],
            "gesamt_s": round(time.monotonic() - t0, 1),
            "erkennung": {"modell": info["model"], "input_tokens": info["input_tokens"],
                          "output_tokens": info["output_tokens"], "sekunden": recognition_s},
            "preissuche": _price_run(price_usage, price_hint),
            "inhalt": None,  # the content text came with the recognition, its tokens are in "erkennung"
        }],
    }
    store.write_json(side_key, sidecar)
    store.update_tags(key, status="offen", ki=ki_status, claimed=None, schritt=None, lauf=None)
    log.info("recognized %s: %s %s (%s %.2f)", copy_id, proposal["titel"], proposal["ausgabe"], ki_status, confidence)
    return _summary(copy_id, sidecar, s)


def _write_inhalt(copy_id: str, store: Store, cfg: dict, s: Settings, claude: anthropic.Anthropic,
                  neu: bool) -> dict | None:
    """(Re)writes the content text of an open copy from its back scan and stores it in the sidecar (ADR-0010)."""
    if not (cfg.get("inhalt") or {}).get("aktiv"):
        raise HTTPException(409, "Inhaltstext ist nicht eingeschaltet (inhalt.aktiv)")
    key = store.pdf_key(EINGANG, copy_id)
    side_key = store.sidecar_key(EINGANG, copy_id)
    if not store.exists(key) or not store.exists(side_key):
        raise HTTPException(404, "scan not recognized yet")
    if store.get_tags(key).get("status") not in REVIEWABLE:
        raise HTTPException(409, "Nur offene oder fehlerhafte Exemplare")
    side = store.read_json(side_key)
    if side["vorschlag"].get("inhalt") and not neu:
        return side["vorschlag"]["inhalt"]
    try:
        back = store.get_bytes(store.image_key(copy_id, 2))
    except storage.NotFound:
        back = None
    started, usage = _utc(), {}
    result = inhalt.schreibe(claude, side["vorschlag"], back, s.inhalt_model or s.anthropic_model,
                             s.inhalt_effort or s.anthropic_effort, cfg, usage_out=usage)
    side["laeufe"] = statistik.entries_of(side) + [{
        "start": started, "zeit": _utc(), "art": "inhalt", "n8n": "", "gesamt_s": usage.get("seconds"),
        "erkennung": None, "preissuche": None, "inhalt": _inhalt_run(usage)}]
    if result is not None:  # a failed rewrite keeps the earlier draft
        side["vorschlag"]["inhalt"] = result
    elif "inhalt" not in side["vorschlag"]:
        side["vorschlag"]["inhalt"] = None
    store.write_json(side_key, side)
    return result


@app.post("/api/scans/{copy_id}/inhalt", dependencies=[Depends(require_token)])
def write_inhalt(copy_id: str, neu: int = 0, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                 s: Settings = Depends(get_settings), claude: anthropic.Anthropic = Depends(get_claude)):
    _check_id(copy_id)
    return _write_inhalt(copy_id, store, cfg, s, claude, bool(neu))


BILD_TEXT = {"unterlage": "freigestellt", "ki": "nach KI-Rahmen geschnitten", "keins": "nicht freigestellt"}


def _expire(store: Store, cfg: dict) -> list[str]:
    """Time limit for a workflow run (pricing.yaml workflow.zeitlimit_min): stuck scans become fehler."""
    minutes = float((cfg.get("workflow") or {}).get("zeitlimit_min", 10))
    expired = store.expire_stuck(minutes * 60)
    if expired:
        log.warning("time limit: %s set to fehler", ", ".join(expired))
    return expired


def _margin_share(cfg: dict) -> float:
    return float((cfg.get("bilder") or {}).get("rand_anteil", 0.04))


def _cut_by_frames(store: Store, copy_id: str, verfahren: list[str], frames, drehungen, rand: float,
                   renders=()) -> list[str]:
    """Rework the stored shop image after recognition (ADR-0007): cut by the model's frame when no plain backdrop was
    found, then turn it upright. The frame is relative to the image the model saw, which is the same image as the
    stored one, only smaller, so it is cut first and turned afterwards."""
    out = list(verfahren)
    for i, (how, frame, grad) in enumerate(zip(verfahren, frames, drehungen)):
        key = store.image_key(copy_id, i + 1)
        if how == "unterlage" and i < len(renders):
            # plain backdrop: turn the uncut photo upright, measure how crooked the comic lies and cut again, so
            # the tilt leaves no dark corners
            straight = pdf.aufrichten(renders[i], grad, rand)
            if straight:
                store.put_bytes(key, pdf.to_jpeg(straight[0], pdf.SHOP_MAX_EDGE), "image/jpeg")
                continue
        cut_it = how == "keins" and frame
        if not cut_it and grad not in (90, 180, 270):
            continue
        try:
            with Image.open(io.BytesIO(store.get_bytes(key))) as im:
                im = im.convert("RGB")
        except (storage.NotFound, OSError) as e:
            log.warning("reworking %s page %d failed: %s", copy_id, i + 1, e)
            continue
        if cut_it:
            im, how = pdf.freistellen(im, box=frame, rand=rand)
            out[i] = how
        store.put_bytes(key, pdf.to_jpeg(pdf.drehen(im, grad), pdf.SHOP_MAX_EDGE), "image/jpeg")
    return out


# Progress of a running recognition, shown live on the review list (ADR-0004)
STEPS = ("bilder", "erkennung", "preissuche")


def _step(store: Store, key: str, step: str, **extra: str | None) -> None:
    store.update_tags(key, schritt=step, **extra)


def _prior_runs(store: Store, side_key: str) -> list[dict]:
    """Run entries of an earlier sidecar (a failed scan that is recognized again keeps its history)."""
    if not store.exists(side_key):
        return []
    try:
        return statistik.entries_of(store.read_json(side_key))
    except (ValueError, KeyError):
        return []


def _price_run(usage: dict, hint: dict | None) -> dict | None:
    """Statistics entry for one price search; None if the search was switched off or not started."""
    if not usage.get("attempts"):
        return None
    return {"modell": usage["model"], "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
            "suchen": usage["searches"], "versuche": usage["attempts"], "sekunden": usage["seconds"],
            "treffer": len(hint["angebote"]) if hint and hint.get("angebote") else 0}


def _inhalt_run(usage: dict) -> dict | None:
    """Statistics entry for one content text; None if the step was off (nothing was called)."""
    if not usage:
        return None
    run = {"modell": usage["model"], "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
           "sekunden": usage["seconds"]}
    if usage.get("fehler"):
        run["fehler"] = usage["fehler"]
    return run


def _summary(copy_id: str, sidecar: dict, s: Settings, already: bool = False) -> dict:
    v = sidecar["vorschlag"]
    return {
        "id": copy_id,
        "status": "offen",
        "bereits_erkannt": already,
        "ki_status": sidecar["ki_status"],
        "konfidenz": sidecar["konfidenz"],
        "titel": v["titel"],
        "ausgabe": v["ausgabe"],
        "verlag": v["verlag"],
        "review_url": f"{s.review_base_url}/review/{copy_id}",
    }


@app.get("/api/scans/{copy_id}/handle", dependencies=[Depends(require_token)])
def scan_handle(copy_id: str, store: Store = Depends(get_store)):
    """Status and shop handle of a scan, for renaming the capture folder on the comic machine (ADR-0007).
    The handle comes from the reviewer's decision, else from the AI proposal; None while neither exists."""
    _check_id(copy_id)
    for prefix in (EINGANG, AKTIV):
        key = store.pdf_key(prefix, copy_id)
        if not store.exists(key):
            continue
        status = "aktiv" if prefix == AKTIV else store.get_tags(key).get("status", "neu")
        handle = None
        side_key = store.sidecar_key(prefix, copy_id)
        if store.exists(side_key):
            side = store.read_json(side_key)
            d = side.get("entscheidung") or side.get("vorschlag") or {}
            if d.get("titel"):
                handle = product_handle(d["titel"], d.get("ausgabe", ""), d.get("verlag", ""))
        return {"id": copy_id, "status": status, "handle": handle}
    raise HTTPException(404, "scan not found")


@app.post("/api/scans/{copy_id}/fail", dependencies=[Depends(require_token)])
async def fail(copy_id: str, request: Request, store: Store = Depends(get_store)):
    _check_id(copy_id)
    body = await request.json() if await request.body() else {}
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404, "scan not in eingang/")
    side_key = store.sidecar_key(EINGANG, copy_id)
    side = store.read_json(side_key) if store.exists(side_key) else {"id": copy_id}
    side.setdefault("fehler", []).append({"am": _utc(), "fehler": str(body.get("fehler", ""))[:2000]})
    store.write_json(side_key, side)
    store.update_tags(key, status="fehler", claimed=None, schritt=None, lauf=None)
    return {"id": copy_id, "status": "fehler"}


@app.post("/api/scans/{copy_id}/retry", dependencies=[Depends(require_token)])
def retry(copy_id: str, store: Store = Depends(get_store)):
    _check_id(copy_id)
    store.update_tags(store.pdf_key(EINGANG, copy_id), status="neu", claimed=None)
    return {"id": copy_id, "status": "neu"}


# --- after confirmation: Shopify, then metadata --------------------------------
# One Shopify call at a time: two copies of a new title confirmed together would both create the product (handle -1).
# shortcut: one process (one replica, one worker), the lock does not span processes; revisit before scaling out.
_SHOP_LOCK = threading.Lock()
WEBHOOK_GRACE_S = 300  # the webhook run of workflow 02 takes seconds; the poll only picks up what it missed


@app.get("/api/scans/confirmed", dependencies=[Depends(require_token)])
def confirmed(store: Store = Depends(get_store)):
    """Confirmed copies for the 15-minute poll of workflow 02. A fresh confirmation belongs to the webhook run:
    both runs at once would each create the product in Shopify (a new title twice, handle "-1")."""
    cutoff = _utc(datetime.now(timezone.utc) - timedelta(seconds=WEBHOOK_GRACE_S))
    ids = []
    for o in store.list_scans(EINGANG):
        if store.get_tags(o.key).get("status") != "bestaetigt":
            continue
        try:
            am = (store.read_json(store.sidecar_key(EINGANG, o.copy_id)).get("entscheidung") or {}).get("am", "")
        except storage.NotFound:
            am = ""
        if am < cutoff:  # ISO timestamps in UTC compare as text
            ids.append(o.copy_id)
    return {"ids": ids}


def _confirmed_sidecar(store: Store, copy_id: str) -> dict:
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        if store.exists(store.pdf_key(AKTIV, copy_id)):
            raise HTTPException(409, "already finalized (aktiv/)")
        raise HTTPException(404, "scan not found")
    if store.get_tags(key).get("status") != "bestaetigt":
        raise HTTPException(409, "scan is not confirmed")
    return store.read_json(store.sidecar_key(EINGANG, copy_id))


@app.post("/api/scans/{copy_id}/shopify", dependencies=[Depends(require_token)])
def to_shopify(copy_id: str, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
               shop: Shopify = Depends(get_shopify)):
    _check_id(copy_id)
    side = _confirmed_sidecar(store, copy_id)
    if side.get("shopify"):
        return {"id": copy_id, **side["shopify"], "created": False}
    d = side["entscheidung"]
    urls = [store.presigned_url(store.image_key(copy_id, p), 6 * 3600) for p in (1, 2)]
    try:
        with _SHOP_LOCK:
            res = shop.add_copy(copy_short_id=storage.short_id(copy_id), proposal=d, zustand=conditions_of(d),
                                price=d["preis"]["final"], image_urls=urls, cfg=cfg, anzahl=d.get("anzahl", 1),
                                inhalt=(d.get("inhalt") or {}).get("text"),
                                sku=f'{cfg["sku"]["praefix"]}{d["sku_nummer"]}' if d.get("sku_nummer") else None,
                                lagerposition=d.get("lagerposition", ""), idempotency_key=copy_id)
    except (ShopifyError, httpx2.HTTPError) as e:
        raise HTTPException(502, f"Shopify: {e}")
    side["shopify"] = {"product_id": res.product_id, "variant_id": res.variant_id, "sku": res.sku,
                       "zusammengefuehrt": res.zusammengefuehrt, "inhalt": res.inhalt, "am": _utc()}
    if res.preis_abweichend:  # the variant keeps the shop's price (ADR-0012)
        side["shopify"]["preis_abweichend"] = res.preis_abweichend
    store.write_json(store.sidecar_key(EINGANG, copy_id), side)
    return {"id": copy_id, **side["shopify"], "created": res.created}


def final_metadata(copy_id: str, side: dict) -> dict:
    d, p, sh = side["entscheidung"], side["entscheidung"]["preis"], side["shopify"]
    return {
        "exemplar-id": copy_id,
        "titel": d["titel"][:200],
        "untertitel": (d.get("untertitel") or "")[:200],
        "ausgabe": d.get("ausgabe", ""),
        "verlag": d.get("verlag", ""),
        "jahr": d.get("jahr") or "",
        "sprache": d.get("sprache", ""),
        "ean": d.get("ean_isbn", ""),
        "ki-konfidenz": side.get("konfidenz", ""),
        "ki-status": side.get("ki_status", ""),
        "ki-zustand": (side.get("vorschlag") or {}).get("zustand_ki", ""),
        "zustand": pricing.condition_key(conditions_of(d)),
        "anzahl": d.get("anzahl", 1),
        "preis-basis-z1": f"{p['basis_z1']:.2f}",
        "preis-quelle": p["quelle"],
        "preis-faktor": p["faktor"],
        "preis-multiplikator": p.get("multiplikator", 1.0),
        "preis-final": f"{p['final']:.2f}",
        "preis-ueberschrieben": "ja" if p.get("ueberschrieben") else "",
        "sku": sh["sku"],
        "kurz-id": storage.short_id(copy_id),
        "lagerposition": d.get("lagerposition", ""),
        "shopify-product-id": sh["product_id"].rsplit("/", 1)[-1],
        "shopify-variant-id": sh["variant_id"].rsplit("/", 1)[-1],
        "gescannt-am": side.get("gescannt_am", ""),
        "bestaetigt-am": d.get("am", ""),
    }


@app.post("/api/scans/{copy_id}/finalize", dependencies=[Depends(require_token)])
def finalize(copy_id: str, store: Store = Depends(get_store)):
    _check_id(copy_id)
    if store.exists(store.pdf_key(AKTIV, copy_id)) and not store.exists(store.pdf_key(EINGANG, copy_id)):
        return {"id": copy_id, "status": "aktiv", "bereits_erledigt": True}
    side = _confirmed_sidecar(store, copy_id)
    if not side.get("shopify"):
        raise HTTPException(409, "not yet in Shopify")
    meta = final_metadata(copy_id, side)
    store.move(copy_id, EINGANG, AKTIV, metadata=meta, tags={"status": "aktiv"})
    return {"id": copy_id, "status": "aktiv", "metadata": meta}


@app.get("/api/report/daily", dependencies=[Depends(require_token)])
def daily_report(hours: int = 24, store: Store = Depends(get_store), s: Settings = Depends(get_settings)):
    return {**report.daily(store, hours=hours), "empfaenger": s.mail_to_daily, "absender": s.mail_from,
            "review_url": f"{s.review_base_url}/review/"}


@app.get("/api/mail-config", dependencies=[Depends(require_token)])
def mail_config(s: Settings = Depends(get_settings)):
    """Recipients for n8n mail nodes (n8n blocks env access in nodes)."""
    return {"from": s.mail_from, "daily": s.mail_to_daily, "alerts": s.mail_to_alerts or s.mail_to_daily}


EMPTY_PROPOSAL = {"titel": "", "untertitel": "", "ausgabe": "", "verlag": "", "jahr": None, "sprache": "",
                  "ean_isbn": "", "coverpreis": None, "waehrung": "", "format": "", "auffaelligkeiten": "",
                  "zustand_ki": None, "zustand_ki_begruendung": ""}


# --- review UI ------------------------------------------------------------------------
def _open_cases(store: Store) -> list[dict]:
    cases = []
    for obj in store.list_scans(EINGANG):
        tags = store.get_tags(obj.key)
        if tags.get("status") in ("offen", "fehler"):
            cases.append({"id": obj.copy_id, "status": tags["status"], "ki": tags.get("ki", ""),
                          "gescannt": obj.last_modified})
    cases.sort(key=lambda c: c["gescannt"])
    return cases


def _shop_cases(store: Store) -> list[dict]:
    """Copies already moved to aktiv/ (in Shopify), newest first, for the greyed-out list group."""
    objs = sorted(store.list_scans(AKTIV), key=lambda o: o.last_modified, reverse=True)[:SHOP_LIST_LIMIT]
    return [{"id": o.copy_id, "status": "aktiv", "ki": "", "gescannt": o.last_modified} for o in objs]


# Status tag -> label for the review UI (lifecycle in storage.py)
STATUS_LABELS = {
    "neu": "Neu",
    "in-arbeit": "Wird erkannt",
    "offen": "Zu prüfen",
    "bestaetigt": "Bestätigt, wartet auf Shop",
    "fehler": "Fehler",
    "aktiv": "Zuletzt in den Shop",
}
REVIEWABLE = ("offen", "fehler")
# Group order on the list page: scans still in workflow 01 on top (live progress, ADR-0004), then work to do,
# then what is still in the pipeline
GROUP_ORDER = ("in-arbeit", "neu", "offen", "fehler", "bestaetigt", "aktiv")
SHOP_LIST_LIMIT = 30  # last copies added to the shop, shown greyed out, newest first (read-only, ADR-0025)


def _inbox_cases(store: Store) -> list[dict]:
    """All scans still in eingang/, whatever their status, oldest first."""
    cases = []
    for obj in store.list_scans(EINGANG):
        tags = store.get_tags(obj.key)
        seit = tags.get("claimed", "")
        cases.append({"id": obj.copy_id, "status": tags.get("status", "neu"), "ki": tags.get("ki", ""),
                      "gescannt": obj.last_modified, "schritt": tags.get("schritt", ""), "lauf": tags.get("lauf", ""),
                      "seit": int(seit) if seit.isdigit() else ""})
    cases.sort(key=lambda c: c["gescannt"])
    return cases


@app.get("/review", include_in_schema=False)
def review_root():
    return RedirectResponse("/review/", status_code=307)


@app.get("/review/", response_class=HTMLResponse, dependencies=[Depends(require_reviewer)])
def review_list(request: Request, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                s: Settings = Depends(get_settings)):
    _expire(store, cfg)
    cases = _inbox_cases(store) + _shop_cases(store)
    details = {}
    for c in cases:
        if c["status"] in ("offen", "bestaetigt", "aktiv"):
            try:
                side = store.read_json(store.sidecar_key(AKTIV if c["status"] == "aktiv" else EINGANG, c["id"]))
                details[c["id"]] = side.get("entscheidung") or side["vorschlag"]
                if c["status"] == "aktiv" and s.shopify_shop_domain and (side.get("shopify") or {}).get("product_id"):
                    c["shop_url"] = (f"https://{s.shopify_shop_domain}/admin/products/"
                                     f"{side['shopify']['product_id'].rsplit('/', 1)[-1]}")
            except (storage.NotFound, KeyError):
                pass
    open_count = sum(c["status"] in REVIEWABLE for c in cases)
    order = list(GROUP_ORDER) + sorted({c["status"] for c in cases} - set(GROUP_ORDER))
    groups = [(st, [c for c in cases if c["status"] == st]) for st in order]
    return templates.TemplateResponse(request, "liste.html", {
        "groups": [(st, cs) for st, cs in groups if cs], "details": details, "open_count": open_count,
        "labels": STATUS_LABELS, "reviewable": REVIEWABLE,
    })


@app.get("/review/statistik", include_in_schema=False)
def review_statistics_root():
    return RedirectResponse("/review/statistik/kosten", status_code=307)


@app.get("/review/statistik/{seite}", response_class=HTMLResponse, dependencies=[Depends(require_reviewer)])
def review_statistics(seite: str, request: Request, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                      s: Settings = Depends(get_settings)):
    if seite not in ("kosten", "einsparung"):
        raise HTTPException(404)
    current = (cfg.get("marktpreis") or {}).get("modell") or s.anthropic_model
    return templates.TemplateResponse(request, "statistik.html", {
        "st": statistik.collect(store, cfg), "seite": seite, "aktuell": current})


@app.get("/review/fortschritt", dependencies=[Depends(require_reviewer)])
def review_progress(ids: str = "", store: Store = Depends(get_store), cfg: dict = Depends(get_cfg)):
    """Status and current workflow step of scans in eingang/, polled by the list page (ADR-0004)."""
    wanted = [i for i in ids.split(",") if i][:50]
    limit_s = float((cfg.get("workflow") or {}).get("zeitlimit_min", 10)) * 60
    for copy_id in wanted:                   # an overdue run turns into fehler without reloading the list
        _check_id(copy_id)
        try:
            seit = store.get_tags(store.pdf_key(EINGANG, copy_id)).get("claimed", "")
        except ClientError:
            continue
        if seit.isdigit() and time.time() - int(seit) > limit_s:
            _expire(store, cfg)
            break
    out = {}
    for copy_id in wanted:
        _check_id(copy_id)
        try:
            tags = store.get_tags(store.pdf_key(EINGANG, copy_id))
        except ClientError:
            out[copy_id] = {"status": "weg"}
            continue
        seit = tags.get("claimed")
        out[copy_id] = {"status": tags.get("status", "neu"), "schritt": tags.get("schritt", ""),
                        "lauf": tags.get("lauf", ""), "seit": int(seit) if seit and seit.isdigit() else None}
    return out


@app.get("/review/erfassung", dependencies=[Depends(require_reviewer)])
def review_capture(ids: str = "", store: Store = Depends(get_store)):
    """Where the comics of the footswitch station are now, polled by the upload page (ADR-0007): the folder uuid
    is the exemplar id. status: wartet (not in S3 yet) | neu | in-arbeit (+schritt) | offen | fehler | bestaetigt
    | aktiv; titel/ausgabe once recognized."""
    wanted = [i for i in ids.split(",") if i][:50]
    out = {}
    for copy_id in wanted:
        _check_id(copy_id)
        entry = {"status": "wartet", "schritt": "", "titel": None, "ausgabe": None,
                 "review_url": f"/review/{copy_id}"}
        for prefix in (EINGANG, AKTIV):
            key = store.pdf_key(prefix, copy_id)
            if not store.exists(key):
                continue
            tags = {} if prefix == AKTIV else store.get_tags(key)
            entry["status"] = "aktiv" if prefix == AKTIV else tags.get("status", "neu")
            entry["schritt"] = tags.get("schritt", "")
            side_key = store.sidecar_key(prefix, copy_id)
            if store.exists(side_key):
                side = store.read_json(side_key)
                d = side.get("entscheidung") or side.get("vorschlag") or {}
                entry["titel"], entry["ausgabe"] = d.get("titel") or None, d.get("ausgabe") or None
            break
        out[copy_id] = entry
    return out


MAX_UPLOAD_BYTES = 25 * 1024 * 1024
UPLOAD_TYPES = ("image/jpeg", "image/png", "image/webp", "image/avif")
templates.env.globals["upload_typen"] = ",".join(UPLOAD_TYPES)


@app.get("/review/hochladen", response_class=HTMLResponse, dependencies=[Depends(require_reviewer)])
def upload_form(request: Request, fehler: str = ""):
    return templates.TemplateResponse(request, "hochladen.html", {"fehler": fehler})


def max_lot_size(cfg: dict) -> int:
    return int((cfg.get("sammelposten") or {}).get("max_anzahl", 999))


@app.post("/review/hochladen", dependencies=[Depends(require_reviewer)])
def upload_photos(cover: UploadFile = File(...), rueckseite: UploadFile = File(...), anzahl: int = Form(1),
                  store: Store = Depends(get_store), s: Settings = Depends(get_settings), cfg: dict = Depends(get_cfg)):
    """Second intake besides the scanner (ADR-0007): two photos -> eingang/{uuid}.pdf, status=neu.
    anzahl > 1: the photos show one sample of a lot of identical copies (ADR-0012), kept as tag until review."""
    def back(msg: str):
        return RedirectResponse(f"/review/hochladen?fehler={quote_plus(msg)}", status_code=303)

    if not 1 <= anzahl <= max_lot_size(cfg):
        return back(f"Anzahl bitte zwischen 1 und {max_lot_size(cfg)}")

    images = []
    for name, f in (("Cover", cover), ("Rückseite", rueckseite)):
        data = f.file.read(MAX_UPLOAD_BYTES + 1)
        if not data:
            return back(f"{name} fehlt")
        if len(data) > MAX_UPLOAD_BYTES:
            return back(f"{name} ist größer als 25 MB")
        images.append(data)
    with _render_slot:
        try:
            scan = pdf.photos_to_scan_pdf(*images)
        except pdf.PdfError as e:
            return back(f"{e}. Erlaubt: JPEG, PNG, WebP, AVIF")
    copy_id = str(uuid.uuid4())
    store.put_new_scan(copy_id, scan, anzahl=anzahl)
    log.info("uploaded photos as %s (%d bytes, %d copies)", copy_id, len(scan), anzahl)
    _notify_n8n(s, copy_id, "scan-neu")  # start workflow 01 now instead of waiting for the 2-minute poll
    return RedirectResponse(f"/review/?hochgeladen={copy_id}", status_code=303)


@app.get("/review/bild/{copy_id}/{page}", dependencies=[Depends(require_reviewer)])
def review_image(copy_id: str, page: int, store: Store = Depends(get_store)):
    _check_id(copy_id)
    if page not in (1, 2):
        raise HTTPException(404)
    try:
        data = store.get_bytes(store.image_key(copy_id, page))
    except storage.NotFound:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/review/{copy_id}/drehen", dependencies=[Depends(require_reviewer)])
def review_turn_photo(copy_id: str, seite: int = Form(...), grad: int = Form(...), store: Store = Depends(get_store)):
    """Turns a shop photo by hand when the model got it wrong (ADR-0007). grad is clockwise: 90, 180 or 270.
    The turn is counted in the sidecar (bilder_manuell) to see how often the model's orientation needs a fix."""
    _check_id(copy_id)
    if seite not in (1, 2) or grad not in (90, 180, 270):
        raise HTTPException(422, "seite 1 oder 2, grad 90, 180 oder 270")
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404)
    if store.get_tags(key).get("status") not in REVIEWABLE:
        raise HTTPException(409, "Nur offene Exemplare können gedreht werden")
    image_key = store.image_key(copy_id, seite)
    try:
        with Image.open(io.BytesIO(store.get_bytes(image_key))) as im:
            turned = pdf.drehen(im.convert("RGB"), grad)
    except storage.NotFound:
        raise HTTPException(404, "Bild nicht gefunden")
    store.put_bytes(image_key, pdf.to_jpeg(turned, pdf.SHOP_MAX_EDGE), "image/jpeg")
    side_key = store.sidecar_key(EINGANG, copy_id)
    if store.exists(side_key):
        side = store.read_json(side_key)
        manual = list(side.get("bilder_manuell") or [0, 0])
        manual[seite - 1] = (manual[seite - 1] + grad) % 360
        side["bilder_manuell"] = manual
        store.write_json(side_key, side)
    return {"v": _image_version(store, copy_id, seite)}


def _image_version(store: Store, copy_id: str, page: int) -> int:
    """Changes whenever the stored photo changes: the browser caches the image for an hour, so the page asks for it
    with ?v=<this> and sees a turned photo at once."""
    try:
        return int(store.head(store.image_key(copy_id, page))["LastModified"].timestamp())
    except (storage.NotFound, KeyError):
        return 0


def _review_neighbours(store: Store, copy_id: str) -> dict | None:
    """Previous/next comic to review, in the order of the list (open ones first, then failed; oldest first), so the
    reviewer can page through without going back to the list. None if this comic is not in that sequence."""
    todo = [c for c in _inbox_cases(store) if c["status"] in REVIEWABLE]
    todo.sort(key=lambda c: REVIEWABLE.index(c["status"]))      # stable: oldest first inside each group
    ids = [c["id"] for c in todo]
    if copy_id not in ids:
        return None
    i = ids.index(copy_id)
    return {"zurueck": ids[i - 1] if i > 0 else None, "weiter": ids[i + 1] if i + 1 < len(ids) else None,
            "nr": i + 1, "von": len(ids)}


def _catalog_hits(side: dict) -> list[dict]:
    """The catalog entries offered in the form, the suggested one first."""
    hint = side.get("preis_vorschlag") or {}
    return [hint, *(hint.get("alternativen") or [])] if hint.get("quelle") == "katalog" else []


@app.get("/review/{copy_id}/katalog/{nr}", dependencies=[Depends(require_reviewer)])
def review_catalog_passage(copy_id: str, nr: int, store: Store = Depends(get_store)):
    """Picture of the catalog passage behind price suggestion `nr` (ADR-0011), never leaves the review."""
    _check_id(copy_id)
    try:
        treffer = _catalog_hits(store.read_json(store.sidecar_key(EINGANG, copy_id)))
        stelle = treffer[nr].get("fundstelle") if 0 <= nr < len(treffer) else None
        if not stelle:
            raise HTTPException(404)
        bild = katalogbild.schluessel(stelle["ausgabe"], stelle["seite"])
        data = katalogbild.passage(store.get_bytes(bild), store.read_json(bild.replace(".jpg", ".json")), stelle)
    except storage.NotFound:
        raise HTTPException(404)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})  # hits can change


@app.get("/review/{copy_id}", response_class=HTMLResponse, dependencies=[Depends(require_reviewer)])
def review_form(copy_id: str, request: Request, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                fehler: str = ""):
    _check_id(copy_id)
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404, "Exemplar ist nicht (mehr) im Eingang")
    tags = store.get_tags(key)
    side_key = store.sidecar_key(EINGANG, copy_id)
    side = store.read_json(side_key) if store.exists(side_key) else {"id": copy_id}
    side.setdefault("ki_status", "nachkontrolle")
    side.setdefault("konfidenz", 0.0)
    side.setdefault("gescannt_am", "")
    side.setdefault("vorschlag", EMPTY_PROPOSAL)
    side.setdefault("preis_vorschlag", None)
    v = side.get("entscheidung") or side["vorschlag"]
    if not v.get("ebay"):  # recognized or confirmed before there were eBay details
        v = {**v, "ebay": side["vorschlag"].get("ebay") or ebay.vorschlag({}, v.get("sprache") or "", cfg)}
    q = quote_plus(" ".join(x for x in (v.get("titel", ""), v.get("untertitel", "")) if x and x != "-"))
    links = {name: url.replace("{q}", q) for name, url in cfg["suchlinks"].items()}
    js_cfg = {
        "faktoren": {str(z): d["faktor"] for z, d in cfg["zustaende"].items()},
        "rundung": cfg["rundung"],
        "multiplikator": cfg["multiplikator"],
        "preisregel": (cfg.get("sammelposten") or {}).get("preisregel", "mittelwert"),
    }
    anzahl = v.get("anzahl") or int(tags.get("anzahl", "1") or 1)
    treffer = _catalog_hits(side)
    seiten = {t["fundstelle"]["seite"]: katalogbild.schluessel(t["fundstelle"]["ausgabe"], t["fundstelle"]["seite"])
              for t in treffer if t.get("fundstelle")}
    mit_bild = {seite for seite, bild in seiten.items() if store.exists(bild)}
    return templates.TemplateResponse(request, "review.html", {
        "nachbarn": _review_neighbours(store, copy_id),
        "treffer": [{**t, "bild": (t.get("fundstelle") or {}).get("seite") in mit_bild} for t in treffer],
        "id": copy_id, "side": side, "v": v, "anzahl": anzahl, "max_anzahl": max_lot_size(cfg),
        "zustaende": conditions_of(v) if v.get("zustaende") or v.get("zustand") is not None else [], "tags": tags, "cfg": cfg, "links": links, "labels": STATUS_LABELS,
        "js_cfg": json.dumps(js_cfg), "fehler": fehler, "preis_vorschlag": side.get("preis_vorschlag"),
        "inhalt_cfg": cfg.get("inhalt") or {},
        "bilder_text": ", ".join(dict.fromkeys(BILD_TEXT.get(b, b) for b in side.get("bilder_verfahren") or [])),
        "bild_v": [_image_version(store, copy_id, page) for page in (1, 2)],
    })


def _reviewable_side(store: Store, copy_id: str) -> tuple[str, dict]:
    """(key, content) of the sidecar of a copy that is still open for the review."""
    _check_id(copy_id)
    key, side_key = store.pdf_key(EINGANG, copy_id), store.sidecar_key(EINGANG, copy_id)
    if not store.exists(key) or not store.exists(side_key):
        raise HTTPException(404)
    if store.get_tags(key).get("status") not in REVIEWABLE:
        raise HTTPException(409, "Nur offene oder fehlerhafte Exemplare")
    return side_key, store.read_json(side_key)


@app.post("/review/{copy_id}/erstausgabe", dependencies=[Depends(require_reviewer)])
def review_first_edition(copy_id: str, erstausgabe: Literal["", "ja", "nein"] = Form(""), store: Store = Depends(get_store),
                         cfg: dict = Depends(get_cfg), kat: katalog.Catalog | None = Depends(get_katalog)):
    """Keeps the answer for the price search and looks the comic up in the catalog again (ADR-0011). The result of a
    paid web search stays; the next one takes the answer into account."""
    side_key, side = _reviewable_side(store, copy_id)
    side["vorschlag"] = {**(side.get("vorschlag") or EMPTY_PROPOSAL), "erstausgabe": erstausgabe}
    if (side.get("preis_vorschlag") or {}).get("quelle") != "booklooker":
        side["preis_vorschlag"] = katalog.suggest(side["vorschlag"], cfg, kat) or side.get("preis_vorschlag")
    store.write_json(side_key, side)
    return RedirectResponse(f"/review/{copy_id}", status_code=303)


@app.post("/review/{copy_id}/preis-suchen", dependencies=[Depends(require_reviewer)])
def review_search_price(copy_id: str, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                        s: Settings = Depends(get_settings), claude: anthropic.Anthropic = Depends(get_claude)):
    """Runs the automatic price search again for an open copy (ADR-0011)."""
    side_key, side = _reviewable_side(store, copy_id)
    started, usage = _utc(), {}
    hint = marktpreis.suggest(claude, side["vorschlag"], cfg, s.anthropic_model, usage_out=usage)
    side["laeufe"] = statistik.entries_of(side) + [{
        "start": started, "zeit": _utc(), "art": "preissuche", "n8n": "", "gesamt_s": usage.get("seconds"),
        "erkennung": None, "preissuche": _price_run(usage, hint)}]
    if hint is None:
        store.write_json(side_key, side)
        return RedirectResponse(f"/review/{copy_id}?fehler=" + quote_plus(
            "Keine passenden Angebote gefunden. Bitte von Hand über die Links suchen."), status_code=303)
    side["preis_vorschlag"] = hint
    side["preis_suche"] = _utc()
    store.write_json(side_key, side)
    return RedirectResponse(f"/review/{copy_id}", status_code=303)


@app.post("/review/{copy_id}/inhalt-neu", dependencies=[Depends(require_reviewer)])
def review_rewrite_inhalt(copy_id: str, store: Store = Depends(get_store), cfg: dict = Depends(get_cfg),
                          s: Settings = Depends(get_settings), claude: anthropic.Anthropic = Depends(get_claude)):
    """'Inhalt neu schreiben' in the review form (ADR-0010)."""
    _check_id(copy_id)
    if _write_inhalt(copy_id, store, cfg, s, claude, neu=True) is None:
        return RedirectResponse(f"/review/{copy_id}?fehler=" + quote_plus(
            "Kein sicherer Inhaltstext gefunden. Bitte von Hand schreiben oder leer lassen."), status_code=303)
    return RedirectResponse(f"/review/{copy_id}", status_code=303)


@app.post("/review/{copy_id}/neu-erkennen", dependencies=[Depends(require_reviewer)])
def review_retry(copy_id: str, store: Store = Depends(get_store)):
    """Puts a failed scan back into the queue; n8n picks it up on the next run."""
    _check_id(copy_id)
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404)
    store.update_tags(key, status="neu", claimed=None, schritt=None, lauf=None)
    return RedirectResponse("/review/", status_code=303)


@app.post("/review/{copy_id}/loeschen", dependencies=[Depends(require_reviewer)])
def review_delete(copy_id: str, store: Store = Depends(get_store)):
    """Moves a reviewable copy to papierkorb/ (ADR-0004); nothing is deleted for good."""
    _check_id(copy_id)
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404)
    if store.get_tags(key).get("status") not in REVIEWABLE:
        raise HTTPException(409, "Nur offene oder fehlerhafte Exemplare können gelöscht werden")
    store.move(copy_id, EINGANG, storage.PAPIERKORB, tags={"status": "geloescht", "geloescht": str(int(time.time()))})
    log.info("moved %s to %s/", copy_id, storage.PAPIERKORB)
    return RedirectResponse(f"/review/?geloescht={copy_id}", status_code=303)


@app.post("/review/{copy_id}/zurueckholen", dependencies=[Depends(require_reviewer)])
def review_reopen(copy_id: str, store: Store = Depends(get_store)):
    """Takes a confirmation back while the copy is not yet in Shopify (ADR-0006); the decision stays as prefill."""
    _check_id(copy_id)
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404, "Exemplar ist nicht (mehr) im Eingang")
    if store.get_tags(key).get("status") != "bestaetigt":
        raise HTTPException(409, "Nur bestätigte Exemplare können zurückgeholt werden")
    side_key = store.sidecar_key(EINGANG, copy_id)
    if store.exists(side_key) and store.read_json(side_key).get("shopify"):
        raise HTTPException(409, "Schon in Shopify angelegt")
    store.update_tags(key, status="offen")
    log.info("reopened %s", copy_id)
    return RedirectResponse(f"/review/{copy_id}", status_code=303)


def _notify_n8n(s: Settings, copy_id: str, hook: str = "comic-bestaetigt") -> None:
    """Best effort: n8n also polls (confirmed comics every 15 min, new scans every 2 min), so a failure
    here loses nothing."""
    try:
        httpx2.post(f"{s.n8n_internal_url}/webhook/{hook}", json={"id": copy_id},
                    headers={"X-Helper-Token": s.helper_token}, timeout=10)
    except httpx2.HTTPError as e:
        log.warning("n8n notify (%s) failed for %s: %s", hook, copy_id, e)


_INHALT_MARKUP = re.compile(r"<[^>]*>|https?://|www\.", re.IGNORECASE)


def _checked_inhalt(text: str, draft: dict | None, geprueft: bool, cfg: dict) -> dict | None:
    """Content text of the confirmed form: {"text", "quelle", "geprueft"} or None. Raises ValueError (shown to the reviewer).

    The source stays that of the draft (also for an edited text), so a text from model knowledge always
    needs the reviewer's check; a text without draft is hand-written ("manuell").
    """
    c = cfg.get("inhalt") or {}
    text = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip().split("\n"))
    if not text:
        return None
    if len(text) > int(c.get("max_zeichen", 600)):
        raise ValueError(f"Inhalt ist zu lang (höchstens {c.get('max_zeichen', 600)} Zeichen)")
    if _INHALT_MARKUP.search(text):
        raise ValueError("Inhalt bitte als reinen Text ohne HTML und Links schreiben")
    quelle = (draft or {}).get("quelle") if draft and draft.get("text") else "manuell"
    if quelle in (c.get("pruefpflicht") or []) and not geprueft:
        raise ValueError("Inhalt: bitte „Text geprüft bestätigen“ ankreuzen (Text stammt aus dem Modellwissen)")
    return {"text": text, "quelle": quelle, "geprueft": geprueft}


def _liste(text: str) -> list[str]:
    return [x.strip() for x in text.split(",") if x.strip()]


@app.post("/review/{copy_id}", dependencies=[Depends(require_reviewer)])
def review_submit(
    copy_id: str,
    store: Store = Depends(get_store),
    cfg: dict = Depends(get_cfg),
    s: Settings = Depends(get_settings),
    titel: str = Form(...),
    untertitel: str = Form(""),
    ausgabe: str = Form(""),
    verlag: str = Form(""),
    jahr: str = Form(""),
    sprache: str = Form(""),
    ean_isbn: str = Form(""),
    format: str = Form(""),
    zustand: list[int] = Form([]),
    anzahl: int = Form(1),
    erstausgabe: Literal["", "ja", "nein"] = Form(""),
    basis_z1: str = Form(""),
    preisquelle: str = Form(...),
    preis_override: str = Form(""),
    preis_multiplikator: str = Form(""),
    katalog_z1: str = Form(""),
    katalog_z2: str = Form(""),
    katalog_z3: str = Form(""),
    notiz: str = Form(""),
    lagerposition: str = Form(""),
    herkunft: str = Form(""),
    charaktere: str = Form(""),
    zeichner_autor: str = Form(""),
    genres: str = Form(""),
    superheldenteams: str = Form(""),
    ursprungsland: str = Form(""),
    inhalt_text: str = Form("", alias="inhalt"),
    inhalt_geprueft: str = Form(""),
):
    _check_id(copy_id)
    key = store.pdf_key(EINGANG, copy_id)
    if not store.exists(key):
        raise HTTPException(404)
    if store.get_tags(key).get("status") not in ("offen", "fehler"):
        raise HTTPException(409, "Exemplar wurde bereits bestätigt")

    def back(msg: str):
        return RedirectResponse(f"/review/{copy_id}?fehler={quote_plus(msg)}", status_code=303)

    def money(x: str) -> float | None:
        x = x.strip().replace("€", "").replace(",", ".")
        return float(x) if x else None

    try:
        basis = money(basis_z1)
        override = money(preis_override)
        katalog = {z: money(v) for z, v in ((1, katalog_z1), (2, katalog_z2), (3, katalog_z3))}
    except ValueError:
        return back("Preis bitte als Zahl eingeben, z. B. 12,50")
    grenzen = cfg["multiplikator"]
    try:
        multiplikator = money(preis_multiplikator) if preis_multiplikator.strip() else float(grenzen["standard"])
    except ValueError:
        multiplikator = 0.0
    if not grenzen["min"] <= multiplikator <= grenzen["max"]:
        return back(f"Preis-Multiplikator bitte als Zahl von {grenzen['min']} bis {grenzen['max']} eingeben, z. B. 1,5")
    katalog = {z: p for z, p in katalog.items() if p and p > 0}
    if preisquelle != "katalog" or basis is None or not katalog.get(1) or abs(katalog[1] - basis) >= 0.005:
        katalog = {}  # the catalog's condition prices only while Z1 is still the catalog's Z1
    if not titel.strip():
        return back("Titel fehlt")
    herkunft = herkunft or cfg["ebay"]["herkunft_standard"]
    if herkunft not in cfg["ebay"]["herkunft"]:
        return back("Herkunft ist unbekannt, bitte aus der Liste wählen")
    lagerposition = lagerposition.strip()
    if not lagerposition:
        return back("Lagerposition fehlt: Regal und Fach eintragen, z. B. Regal1/Fach2")
    if not any(ch.isdigit() for ch in lagerposition):
        return back("Lagerposition ist zu ungenau: bitte den Platz mit Nummer eintragen, z. B. Regal1/Fach2")
    if len(lagerposition) > 60:
        return back("Lagerposition ist zu lang (max. 60 Zeichen)")
    if basis is None:
        return back("Zustand-1-Preis fehlt (Booklooker, Comicguide, Katalog oder Coverpreis)")
    if not zustand:
        return back("Zustand fehlt")
    if not 1 <= anzahl <= max_lot_size(cfg):
        return back(f"Anzahl bitte zwischen 1 und {max_lot_size(cfg)}")
    if anzahl == 1 and len(set(zustand)) > 1:
        return back("Mehrere Zustände nur bei einem Sammelposten (Anzahl größer 1)")
    try:
        zustaende = pricing.condition_range(zustand, cfg)
        price = pricing.calculate(basis, zustaende, preisquelle, cfg, katalog=katalog,
                                  multiplikator=multiplikator).as_dict()
    except ValueError as e:
        return back(str(e))
    if katalog:
        price["katalog"] = {str(z): p for z, p in sorted(katalog.items())}
    zustand_wert = zustaende[0] if len(zustaende) == 1 else pricing.condition_key(zustaende)
    if override is not None:
        if override <= 0:
            return back("Überschriebener Preis muss größer 0 sein")
        price.update(final=round(override, 2), ueberschrieben=True)

    side_key = store.sidecar_key(EINGANG, copy_id)
    side = store.read_json(side_key) if store.exists(side_key) else {"id": copy_id}
    side.setdefault("vorschlag", EMPTY_PROPOSAL)
    try:
        content = _checked_inhalt(inhalt_text, side["vorschlag"].get("inhalt"), bool(inhalt_geprueft), cfg)
    except ValueError as e:
        return back(str(e))
    # the shop's running number is given once; confirming again after "Zurückholen" keeps it
    sku_nummer = (side.get("entscheidung") or {}).get("sku_nummer") or store.claim_sku_number(
        copy_id, int(cfg["sku"]["nummer_start"]))
    side["entscheidung"] = {
        "titel": titel.strip(), "untertitel": untertitel.strip(), "ausgabe": ausgabe.strip() or "-",
        "verlag": verlag.strip(), "jahr": int(jahr) if jahr.strip().isdigit() else None,
        "sprache": sprache.strip().lower(), "ean_isbn": ean_isbn.strip(), "format": format.strip(),
        "zustand": zustand_wert, "zustaende": zustaende, "anzahl": anzahl, "erstausgabe": erstausgabe,
        "preis": price, "notiz": notiz.strip()[:2000], "am": _utc(), "inhalt": content,
        "korrigiert": any(
            (str(side["vorschlag"].get(f) or "") != str(val).strip())
            for f, val in (("titel", titel), ("ausgabe", ausgabe), ("verlag", verlag))
        ),
        "sku_nummer": sku_nummer, "lagerposition": lagerposition,
        "ebay": {"herkunft": herkunft, "charaktere": _liste(charaktere), "zeichner_autor": _liste(zeichner_autor),
                 "genres": _liste(genres), "superheldenteams": _liste(superheldenteams),
                 "ursprungsland": ursprungsland.strip()},
    }
    store.write_json(side_key, side)
    store.update_tags(key, status="bestaetigt")
    _notify_n8n(s, copy_id)

    nxt = next((c["id"] for c in _open_cases(store) if c["status"] == "offen" and c["id"] != copy_id), None)
    return RedirectResponse(f"/review/{nxt}" if nxt else "/review/?fertig=1", status_code=303)
