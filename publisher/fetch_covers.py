"""인스타 표지 사진 자동 받기 (맥퀸님 2026-12-12: 표지가 계속 겹침, 매번 사진을 직접 넣을 수 없음).

covers/requests/<글 id>.json = {"id", "queries": ["Kyoto alley winter", "Kyoto"], "place": ["kyoto"], "exclude": []}
→ Pixabay **무료 사진만**(pixabay.com 콘텐츠 · Pixabay CDN 파일. 유료 스톡·스폰서 결과는 절대 안 받음) 실사(세로 우선, 사람·차·브랜드 제외, pixabay.com 콘텐츠만) 1장을 받아
covers/photos/<글 id>.jpg + <글 id>.json(출처: pixabay_id, page, user, tags, query)로 저장한다.
이미 받은 글은 건너뛴다. 최근에 쓴 사진(covers/used.json)은 다시 쓰지 않는다.
게시 동기화 작업이 이 사진으로 표지를 다시 만든다(맥퀸님이 직접 넣은 사진이 있으면 그게 우선).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from make_reels import BAN, UA, pixabay_photos, download, photo_by_id, _font  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
import io  # noqa: E402
import urllib.parse, urllib.request  # noqa: E402

ROOT = Path(os.environ.get("MEDIA_REPO", "."))
REQ, OUT, USED = ROOT / "covers" / "requests", ROOT / "covers" / "photos", ROOT / "covers" / "used.json"


# 사람이 나오는 사진은 쓰지 않는다(초상권 · 맥퀸님 기준: 사람 없는 장면). 태그로 거른다.
PEOPLE = {"kimono", "costume", "model", "portrait", "bride", "groom", "wedding", "geisha", "traveler", "traveller", "tourist",
          "child", "children", "kid", "lady", "female", "male", "couple", "family", "hands", "hand", "selfie", "adult", "young",
          "boy", "girl", "men", "women", "human", "fashion", "dress", "backpacker", "hiker", "monk", "student",
          "people", "person", "man", "woman", "pedestrian", "crowd", "walking"}
# 종교 의식·경전 사진은 여행 표지로 쓰지 않는다 (건축물로서의 사원·성당은 괜찮음)
RELIGION = {"quran", "koran", "bible", "ramadan", "pray", "prayer", "praying", "allah", "worship", "rosary"}


def choose(hits: list[dict], used: set[int], place: list[str], exclude: list[str]) -> dict | None:
    ok = choose_all(hits, used, place, exclude)
    return ok[0] if ok else None


def choose_all(hits: list[dict], used: set[int], place: list[str], exclude: list[str]) -> list[dict]:
    ban = set(BAN) | PEOPLE | RELIGION | {e.lower() for e in exclude}
    ok = []
    for h in hits:
        # 무료만 (맥퀸님 2026-12-12, 반드시): Pixabay 자체 무료 콘텐츠만. 페이지가 pixabay.com이고 파일이 Pixabay CDN인 것.
        # 유료 스톡(iStock·Getty 등 스폰서 결과)·외부 링크는 절대 받지 않는다.
        img = str(h.get("largeImageURL") or h.get("webformatURL") or "")
        if not str(h.get("pageURL", "")).startswith("https://pixabay.com/") or not img.startswith("https://pixabay.com/get/") and not img.startswith("https://cdn.pixabay.com/"):
            continue
        if any(w in (str(h.get("pageURL", "")) + img).lower() for w in ("istock", "getty", "shutterstock", "sponsored", "adobe")) or h.get("id") in used:
            continue
        tags = {t.strip() for t in str(h.get("tags", "")).lower().split(",")}
        if tags & ban:
            continue
        if place and not any(p.lower() in str(h.get("tags", "")).lower() for p in place):
            continue
        w, hgt = h.get("imageWidth", 0), h.get("imageHeight", 0)
        if min(w, hgt) < 1080:
            continue
        portrait = hgt >= w * 1.05
        ok.append((portrait, h.get("likes", 0) + h.get("downloads", 0) / 50, h))
    ok.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [x[2] for x in ok]


def pexels_pick(q: str, key: str, used_px: set[int], place: list[str], exclude: list[str]) -> dict | None:
    """Pixabay에서 못 찾으면 Pexels(무료 사진만 있는 곳 — 유료 결과 없음). 사람 나오는 사진은 설명(alt)으로 거른다."""
    url = "https://api.pexels.com/v1/search?" + urllib.parse.urlencode({"query": q, "orientation": "portrait", "per_page": 40, "size": "large"})
    req = urllib.request.Request(url, headers={**UA, "Authorization": key})
    with urllib.request.urlopen(req, timeout=30) as r:
        photos = json.loads(r.read().decode()).get("photos", [])
    ban = set(BAN) | PEOPLE | RELIGION | {e.lower() for e in exclude} | {"person", "people", "woman", "man", "tourist", "visitors", "walking", "standing", "sitting"}
    for ph in photos:
        page, alt = str(ph.get("url", "")), str(ph.get("alt", "")).lower()
        src = (ph.get("src") or {}).get("large2x") or (ph.get("src") or {}).get("original") or ""
        if not page.startswith("https://www.pexels.com/") or not src.startswith("https://images.pexels.com/") or ph.get("id") in used_px:
            continue
        words = set(alt.replace(",", " ").replace(".", " ").split())
        if words & ban:
            continue
        if place and not any(p.lower() in alt or p.lower() in page.lower() for p in place):
            continue
        if min(ph.get("width", 0), ph.get("height", 0)) < 1080:
            continue
        return {"id": ph["id"], "pageURL": page, "largeImageURL": src, "user": ph.get("photographer"), "tags": ph.get("alt"), "source": "pexels"}
    return None


def make_sheet(cands: list, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tw, pad, lab, cols = 300, 10, 48, 6
    rows = max(1, (len(cands) + cols - 1) // cols)
    img = Image.new("RGB", (pad + cols * (tw + pad), pad + rows * (tw + lab + pad)), (24, 26, 30))
    d = ImageDraw.Draw(img); f, fs = _font("Bold", 20), _font("SemiBold", 15)
    for i, (q, h) in enumerate(cands):
        x, y = pad + (i % cols) * (tw + pad), pad + (i // cols) * (tw + lab + pad)
        try:
            with urllib.request.urlopen(urllib.request.Request(h.get("webformatURL") or h.get("previewURL"), headers=UA), timeout=30) as resp:
                im = Image.open(io.BytesIO(resp.read())).convert("RGB")
            s_ = min(im.size); im = im.crop(((im.width - s_) // 2, (im.height - s_) // 2, (im.width + s_) // 2, (im.height + s_) // 2)).resize((tw, tw))
            img.paste(im, (x, y))
        except Exception:
            d.rectangle((x, y, x + tw, y + tw), fill=(60, 60, 60))
        d.text((x, y + tw + 4), f"id {h['id']} · {h.get('imageWidth')}x{h.get('imageHeight')}", font=f, fill=(46, 204, 170))
        d.text((x, y + tw + 27), f"{q} · {str(h.get('tags', ''))[:28]}", font=fs, fill=(170, 170, 170))
    img.save(out, quality=82)


def main() -> int:
    key = os.environ.get("PIXABAY_API_KEY", "")
    if not key:
        print("PIXABAY_API_KEY 없음"); return 1
    OUT.mkdir(parents=True, exist_ok=True)
    used_list = json.loads(USED.read_text()) if USED.exists() else []
    used = set(used_list)
    done = 0
    for f in sorted(REQ.glob("*.json")):
        r = json.loads(f.read_text(encoding="utf-8"))
        rid = r.get("id") or f.stem
        if (OUT / f"{rid}.jpg").exists() or (OUT / f"{rid}.none.json").exists():
            continue
        pick, q_used = None, ""
        if r.get("candidates"):  # 후보 사진표만 만든다 → Claude/맥퀸님이 보고 pixabay_id로 고름
            sheet = ROOT / "covers" / "candidates" / f"{rid}.jpg"
            if sheet.exists():
                continue
            cands, seen = [], set()
            for q in r.get("queries") or []:
                try:
                    for h in choose_all(pixabay_photos(q, key), used, r.get("place") or [], r.get("exclude") or [])[:6]:
                        if h["id"] not in seen:
                            seen.add(h["id"]); cands.append((q, h))
                except Exception as e:  # noqa: BLE001
                    print(f"{rid}: 검색 실패 {q}: {e}")
            make_sheet(cands, sheet); print(f"{rid}: 후보 {len(cands)}장 → {sheet}"); continue
        if r.get("pixabay_id"):
            pick = photo_by_id(int(r["pixabay_id"]), key); q_used = f"id {r['pixabay_id']}"
        for q in ([] if (pick or r.get("source") == "pexels") else (r.get("queries") or [])):  # source: "pexels"면 Pexels만 (시험용)
            try:
                pick = choose(pixabay_photos(q, key), used, r.get("place") or [], r.get("exclude") or [])
            except Exception as e:  # noqa: BLE001
                print(f"{rid}: 검색 실패 {q}: {e}")
            # 장소 조건을 빼고 다시 찾지 않는다 (2026-12-12: 가나자와 글에 알프스, KL 글에 종교 사진이 걸림).
            # 장소에 맞는 사진이 없으면 무드 배경을 쓴다.
            if pick:
                q_used = q
                break
        pkey = os.environ.get("PEXELS_API_KEY", "")
        if not pick and pkey:  # Pixabay에 없으면 Pexels (둘 다 무료만)
            used_px = {u for u in used if isinstance(u, str) and u.startswith("px")}
            for q in r.get("queries") or []:
                try:
                    pick = pexels_pick(q, pkey, {int(u[2:]) for u in used_px}, r.get("place") or [], r.get("exclude") or [])
                except Exception as e:  # noqa: BLE001
                    print(f"{rid}: Pexels 실패 {q}: {e}")
                if pick:
                    q_used = q
                    break
        if not pick:
            (OUT / f"{rid}.none.json").write_text(json.dumps({"id": rid, "reason": "맞는 사진 없음"}, ensure_ascii=False))
            print(f"{rid}: 맞는 사진 없음 → 무드 배경 그대로"); continue
        download(pick.get("largeImageURL") or pick.get("webformatURL"), OUT / f"{rid}.jpg")
        src_name = pick.get("source", "pixabay")
        (OUT / f"{rid}.json").write_text(json.dumps({"id": rid, "query": q_used, "source": src_name, "pixabay_id" if src_name == "pixabay" else "pexels_id": pick["id"], "page": pick.get("pageURL"),
                                                   "user": pick.get("user"), "tags": pick.get("tags")}, ensure_ascii=False, indent=1))
        uid = pick["id"] if src_name == "pixabay" else f"px{pick['id']}"
        used_list = [uid] + used_list; used.add(uid); done += 1
        print(f"{rid}: {pick.get('pageURL')}")
    USED.write_text(json.dumps(used_list[:500]))
    print(f"받은 표지 사진 {done}장")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
