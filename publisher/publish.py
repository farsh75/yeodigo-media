"""여디고 게시기 — 공개 저장소(yeodigo-media)의 GitHub Actions에서 돈다.

queue/<id>.json 중 발행 시각이 지난 글을 스레드·인스타에 올리고 results/<id>.json에 결과를 남긴다.
표준 라이브러리만 쓴다(Actions에서 설치 없이 실행).

환경 변수 (GitHub Secrets / Variables)
  IG_ACCESS_TOKEN, IG_USER_ID            인스타 (시스템 사용자 토큰 + 인스타 비즈니스 계정 ID)
  THREADS_ACCESS_TOKEN, THREADS_USER_ID  스레드
  PUBLISH_ENABLED                        true/false. 비어 있으면 publisher/config.json의 publish_enabled를 따름. 꺼져 있으면 드라이런
  MEDIA_BASE_URL                         이미지 공개 주소 앞부분 (예: https://raw.githubusercontent.com/farsh75/yeodigo-media/main)
  IG_GRAPH_VERSION (기본 v23.0), THREADS_GRAPH_VERSION (기본 v1.0)
  MAX_PER_RUN (기본 3)                   한 번에 올리는 최대 개수 (실수로 몰아 올리기 방지)
  MIN_GAP_MINUTES (기본 60)              같은 채널에 연달아 올릴 때 최소 간격(분). 밀린 글이 쌓여 있어도 한 채널에
                                         한 번에 몰아 올리지 않고 이 간격을 두고 하나씩 (맥퀸님 2026-11-15)
  ONLY_ID                                이 id 하나만 (시험 게시용)
  IG_MIN_GAP_MINUTES (기본 300)          인스타만 따로 쓰는 최소 간격. 11월 행동 차단(2207051) 뒤라 천천히 (맥퀸님 2026-12-12)
  IG_MAX_PER_DAY (기본 2)                인스타 하루(한국 시간) 최대 게시 수. 정규 1 + 밀린 글 1
  VIDEO_BASE_URL                         스레드 영상 공개 주소 앞부분. 비면 jsDelivr(현재 커밋)로 만든다 — raw는 영상 형식을 안 알려 줌

queue/<id>.json 형식 (yeodigo_content export-queue가 만든다)
  {id, channel: threads|instagram, slot: ISO8601, approved_at, text, replies: [..], caption, images: ["images/<id>/01.jpg", ...]}
  영상 글은 images 대신 video: "reels/out/<릴스 id>.mp4" (인스타 = 릴스, 스레드 = 영상 글). lane: "backlog"는 밀린 글 표시
results/<id>.json
  {id, status: published|failed, at, media_id, permalink, error, reply_ids}
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("MEDIA_REPO", "."))
QUEUE, RESULTS = ROOT / "queue", ROOT / "results"
# 인스타: 새 앱은 시스템 사용자 토큰(만료 없음) → graph.facebook.com. 인스타 로그인 토큰이면 IG_API_HOST=https://graph.instagram.com
IG_HOST = os.environ.get("IG_API_HOST", "https://graph.facebook.com")
TH_HOST = "https://graph.threads.net"


class PublishError(Exception):
    pass


def _req(method: str, url: str, params: dict | None = None, opener=urllib.request.urlopen) -> dict:
    data = None
    if params:
        enc = urllib.parse.urlencode(params)
        if method == "GET":
            url = url + ("&" if "?" in url else "?") + enc
        else:
            data = enc.encode()
    r = urllib.request.Request(url, data=data, method=method)
    try:
        with opener(r, timeout=60) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:500]
        raise PublishError(f"HTTP {e.code} {url.split('?')[0]}: {body}") from None


class Api:
    """HTTP 호출을 한곳에 모아 테스트에서 바꿔 끼울 수 있게."""

    def __init__(self, call=_req, sleep=time.sleep):
        self.call, self.sleep = call, sleep


def media_url(path: str) -> str:
    base = os.environ.get("MEDIA_BASE_URL", "").rstrip("/")
    if not base:
        raise PublishError("MEDIA_BASE_URL이 없음")
    return f"{base}/{path.lstrip('/')}"


def video_url(path: str) -> str:
    """스레드가 가져갈 영상 주소. raw.githubusercontent는 형식을 octet-stream으로 줘서, 기본은 jsDelivr(지금 커밋 고정)."""
    base = os.environ.get("VIDEO_BASE_URL", "").rstrip("/")
    if not base:
        import subprocess
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        repo = os.environ.get("GITHUB_REPOSITORY", "farsh75/yeodigo-media")
        base = f"https://cdn.jsdelivr.net/gh/{repo}@{sha or 'main'}"
    return f"{base}/{path.lstrip('/')}"


def _upload_bytes(url: str, token: str, data: bytes, opener=urllib.request.urlopen) -> dict:
    r = urllib.request.Request(url, data=data, method="POST", headers={
        "Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))})
    try:
        with opener(r, timeout=300) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise PublishError(f"HTTP {e.code} 영상 올리기: {e.read().decode(errors='replace')[:300]}") from None


# ---------------- 스레드 ----------------
def _th_wait(api: Api, ver: str, cid: str, token: str, tries: int = 20) -> None:  # 영상은 tries를 늘려 부른다
    for _ in range(tries):
        st = api.call("GET", f"{TH_HOST}/{ver}/{cid}", {"fields": "status,error_message", "access_token": token})
        s = st.get("status")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise PublishError(f"스레드 컨테이너 {s}: {st.get('error_message', '')}")
        api.sleep(3)
    raise PublishError("스레드 컨테이너 준비 시간 초과")


def publish_threads(post: dict, api: Api) -> dict:
    token, uid = os.environ["THREADS_ACCESS_TOKEN"], os.environ["THREADS_USER_ID"]
    ver = os.environ.get("THREADS_GRAPH_VERSION", "v1.0")
    p = {"text": post["text"], "access_token": token}
    imgs = post.get("images") or []
    if post.get("video"):
        p.update(media_type="VIDEO", video_url=video_url(post["video"]))
    elif len(imgs) > 1:  # 사진 표지 + 요약 카드 (맥퀸님 2026-12-16) → 캐러셀
        p.update(media_type="CAROUSEL")
    elif imgs:
        p.update(media_type="IMAGE", image_url=media_url(imgs[0]))
    else:
        p.update(media_type="TEXT")
    if len(p["text"]) > 500:
        raise PublishError(f"스레드 글이 500자를 넘음({len(p['text'])}자)")
    if p["media_type"] == "CAROUSEL":
        kids = []
        for im in imgs[:20]:
            k = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads",
                         {"media_type": "IMAGE", "image_url": media_url(im), "is_carousel_item": "true", "access_token": token})["id"]
            _th_wait(api, ver, k, token)
            kids.append(k)
        p["children"] = ",".join(kids)
    cid = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads", p)["id"]
    try:
        _th_wait(api, ver, cid, token, tries=100 if post.get("video") else 20)
    except PublishError:
        if not post.get("video"):
            raise
        # jsDelivr 주소가 안 되면 raw 주소로 한 번 더
        p["video_url"] = media_url(post["video"])
        cid = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads", p)["id"]
        _th_wait(api, ver, cid, token, tries=100)
    mid = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads_publish", {"creation_id": cid, "access_token": token})["id"]
    reply_ids, parent = [], mid
    for txt in post.get("replies") or []:
        api.sleep(2)
        rc = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads",
                      {"media_type": "TEXT", "text": txt, "reply_to_id": parent, "access_token": token})["id"]
        _th_wait(api, ver, rc, token)
        rid = api.call("POST", f"{TH_HOST}/{ver}/{uid}/threads_publish", {"creation_id": rc, "access_token": token})["id"]
        reply_ids.append(rid)
        parent = rid  # 이어쓰기는 앞 글에 이어 단다
    link = api.call("GET", f"{TH_HOST}/{ver}/{mid}", {"fields": "permalink", "access_token": token}).get("permalink", "")
    return {"media_id": mid, "permalink": link, "reply_ids": reply_ids}


# ---------------- 인스타 ----------------
def _ig_wait(api: Api, ver: str, cid: str, token: str, tries: int = 30) -> None:
    for _ in range(tries):
        st = api.call("GET", f"{IG_HOST}/{ver}/{cid}", {"fields": "status_code,status", "access_token": token})
        s = st.get("status_code")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise PublishError(f"인스타 컨테이너 {s}: {st.get('status', '')}")
        api.sleep(4)
    raise PublishError("인스타 컨테이너 준비 시간 초과")


def publish_instagram(post: dict, api: Api) -> dict:
    token, uid = os.environ["IG_ACCESS_TOKEN"], os.environ["IG_USER_ID"]
    ver = os.environ.get("IG_GRAPH_VERSION", "v23.0")
    imgs = post.get("images") or []
    if post.get("video"):
        return _publish_reel(post, api, token, uid, ver)
    if not imgs:
        raise PublishError("인스타 글에 이미지가 없음")
    if len(imgs) > 10:
        raise PublishError("인스타 캐러셀은 10장까지")
    caption = post.get("caption", "")
    if len(imgs) == 1:
        cid = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media",
                       {"image_url": media_url(imgs[0]), "caption": caption, "access_token": token})["id"]
    else:
        kids = []
        for im in imgs:
            k = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media",
                         {"image_url": media_url(im), "is_carousel_item": "true", "access_token": token})["id"]
            _ig_wait(api, ver, k, token)
            kids.append(k)
        cid = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media",
                       {"media_type": "CAROUSEL", "children": ",".join(kids), "caption": caption, "access_token": token})["id"]
    _ig_wait(api, ver, cid, token)
    try:
        mid = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media_publish", {"creation_id": cid, "access_token": token})["id"]
    except PublishError:
        # 행동 차단(403, subcode 2207051) 상태에선 403이 와도 실제로 올라가는 경우가 있음 → 방금 올라간 글이 있으면 성공으로 봄
        mid = _ig_just_posted(api, ver, uid, token)
        if not mid:
            raise
    link = api.call("GET", f"{IG_HOST}/{ver}/{mid}", {"fields": "permalink", "access_token": token}).get("permalink", "")
    return {"media_id": mid, "permalink": link}


def _publish_reel(post: dict, api: Api, token: str, uid: str, ver: str) -> dict:
    """릴스: 영상 파일을 메타 서버에 직접 올린다(재개 업로드). 공개 주소가 필요 없어 형식 문제가 없음."""
    path = ROOT / post["video"]
    if not path.exists():
        raise PublishError(f"영상 파일이 없음: {post['video']}")
    c = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media", {"media_type": "REELS", "upload_type": "resumable",
                 "caption": post.get("caption", ""), "share_to_feed": "true", "access_token": token})
    cid = c["id"]
    up = getattr(api, "upload", _upload_bytes)
    up(c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ver}/{cid}", token, path.read_bytes())
    _ig_wait(api, ver, cid, token, tries=75)
    try:
        mid = api.call("POST", f"{IG_HOST}/{ver}/{uid}/media_publish", {"creation_id": cid, "access_token": token})["id"]
    except PublishError:
        mid = _ig_just_posted(api, ver, uid, token)
        if not mid:
            raise
    link = api.call("GET", f"{IG_HOST}/{ver}/{mid}", {"fields": "permalink", "access_token": token}).get("permalink", "")
    return {"media_id": mid, "permalink": link}


def _ig_just_posted(api: Api, ver: str, uid: str, token: str, within_s: int = 300) -> str:
    try:
        data = api.call("GET", f"{IG_HOST}/{ver}/{uid}/media", {"fields": "id,timestamp", "limit": "1", "access_token": token}).get("data") or []
        if data:
            ts = datetime.fromisoformat(data[0]["timestamp"].replace("Z", "+00:00").replace("+0000", "+00:00"))
            if (datetime.now(timezone.utc) - ts).total_seconds() < within_s:
                return data[0]["id"]
    except (PublishError, KeyError, ValueError):
        pass
    return ""


def paused_channels() -> set[str]:
    """publisher/config.json의 paused_channels에 있는 채널은 올리지 않음 (예: 인스타 차단 중)."""
    try:
        cfg = json.loads((ROOT / "publisher" / "config.json").read_text(encoding="utf-8"))
        return set(cfg.get("paused_channels") or [])
    except (OSError, ValueError):
        return set()


# ---------------- 실행 ----------------
def due_posts(now: datetime) -> list[dict]:
    out = []
    only = os.environ.get("ONLY_ID", "").strip()
    for f in sorted(QUEUE.glob("*.json")):
        post = json.loads(f.read_text(encoding="utf-8"))
        if only and post.get("id") != only:
            continue
        if (RESULTS / f.name).exists():
            continue  # 이미 처리함(성공·실패 모두). 다시 올리려면 결과 파일을 지운다
        if not post.get("approved_at"):
            continue  # 승인 안 된 글은 절대 올리지 않음
        if not only and datetime.fromisoformat(post["slot"]) > now:
            continue
        out.append(post)
    return sorted(out, key=lambda p: p["slot"])


def is_live() -> bool:
    """자동 게시 스위치. 환경 변수 PUBLISH_ENABLED(true/false)가 있으면 그걸, 없으면 publisher/config.json의 publish_enabled."""
    env = os.environ.get("PUBLISH_ENABLED", "").strip().lower()
    if env in ("true", "false"):
        return env == "true"
    cfg = ROOT / "publisher" / "config.json"
    try:
        return bool(json.loads(cfg.read_text(encoding="utf-8")).get("publish_enabled"))
    except (OSError, ValueError):
        return False


def last_posted() -> dict[str, datetime]:
    """채널별 마지막 게시 시각 (results 파일의 at, 성공한 것만)."""
    last: dict[str, datetime] = {}
    for f in RESULTS.glob("*.json"):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            if r.get("status") != "published":
                continue
            t = datetime.fromisoformat(r["at"])
        except (ValueError, KeyError, OSError):
            continue
        ch = r.get("channel", "")
        if ch not in last or t > last[ch]:
            last[ch] = t
    return last


def gap_minutes(ch: str = "") -> int:
    if ch == "instagram":
        return int(os.environ.get("IG_MIN_GAP_MINUTES", "300"))
    return int(os.environ.get("MIN_GAP_MINUTES", "60"))


def _kst_day(t: datetime) -> str:
    from datetime import timedelta
    return (t.astimezone(timezone.utc) + timedelta(hours=9)).strftime("%Y-%m-%d")


def posted_today(ch: str, now: datetime) -> int:
    n = 0
    for f in RESULTS.glob("*.json"):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            if r.get("channel") == ch and r.get("status") == "published" and _kst_day(datetime.fromisoformat(r["at"])) == _kst_day(now):
                n += 1
        except (ValueError, KeyError, OSError):
            continue
    return n


def run(now: datetime | None = None, api: Api | None = None) -> list[dict]:
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    api = api or Api()
    live = is_live()
    limit = int(os.environ.get("MAX_PER_RUN", "3"))
    RESULTS.mkdir(parents=True, exist_ok=True)
    last = last_posted()
    only = bool(os.environ.get("ONLY_ID", "").strip())
    picked, used = [], set(paused_channels())
    for post in due_posts(now):  # 채널마다 한 번에 1건, 그 채널 마지막 글에서 간격이 지난 경우만
        ch = post["channel"]
        if not only and (ch in used or (ch in last and now - last[ch] < timedelta(minutes=gap_minutes(ch)))):
            continue
        if not only and ch == "instagram" and posted_today(ch, now) >= int(os.environ.get("IG_MAX_PER_DAY", "2")):
            continue  # 인스타 하루 상한 (한국 시간 기준)
        picked.append(post)
        used.add(ch)
    done = []
    for post in picked[:limit]:
        if not live:
            print(f"[드라이런] {post['id']} ({post['channel']}, {post['slot']}) " + (f"영상 {post['video']}" if post.get("video") else f"이미지 {len(post.get('images') or [])}장"))
            continue
        res = {"id": post["id"], "channel": post["channel"], "at": now.isoformat()}
        try:
            fn = publish_threads if post["channel"] == "threads" else publish_instagram
            res.update(status="published", **fn(post, api))
            print(f"[게시] {post['id']} → {res.get('permalink')}")
        except (PublishError, KeyError) as e:
            res.update(status="failed", error=str(e))
            print(f"[실패] {post['id']}: {e}", file=sys.stderr)
        (RESULTS / f"{post['id']}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        done.append(res)
    return done


def _git(*args: str) -> None:
    import subprocess
    subprocess.run(["git", *args], cwd=ROOT, check=False)


def _save_results() -> None:
    _git("add", "results")
    import subprocess
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=ROOT).returncode != 0:
        _git("commit", "-m", "publish results")
        _git("pull", "--rebase", "-q")
        _git("push", "-q")


def pending_slots() -> list[datetime]:
    out = []
    for f in QUEUE.glob("*.json"):
        if (RESULTS / f.name).exists():
            continue
        try:
            post = json.loads(f.read_text(encoding="utf-8"))
            if post.get("approved_at"):
                out.append(datetime.fromisoformat(post["slot"]))
        except (ValueError, KeyError):
            continue
    return sorted(out)


def nxt_gap(now: datetime) -> datetime:
    """간격 때문에 미룬 글을 다시 볼 시각: 가장 이른 채널의 '마지막 게시 + 간격'."""
    from datetime import timedelta
    ts = [t + timedelta(minutes=gap_minutes(ch)) for ch, t in last_posted().items()]
    return min([t for t in ts if t > now] or [now])


def watch(minutes: int, api: Api | None = None) -> list[dict]:
    """GitHub 예약 실행(cron)은 몇 시간씩 늦거나 빠지는 일이 있어서, 동기화 작업이 내보낸 직후 이 모드로 한 번 띄운다.
    정해진 시간(분) 동안 깨어 있으면서 시각이 된 글을 바로 올리고, 15분마다 저장소를 다시 받아 새로 들어온 글도 챙긴다.
    남은 시간 안에 올릴 글이 없으면 일찍 끝낸다."""
    import time
    from datetime import timedelta
    end = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    allres: list[dict] = []
    while True:
        _git("pull", "--rebase", "-q")
        res = run(api=api)
        if res:
            allres += res
            _save_results()
        now = datetime.now(timezone.utc)
        upcoming = [max(t, nxt_gap(now)) for t in pending_slots() if t <= end]
        upcoming = sorted(t for t in upcoming if t <= end)
        if now >= end or not upcoming:
            print(f"[대기 끝] 남은 글 {len(pending_slots())}개, 이번 창 안에 올릴 글 없음" if not upcoming else "[대기 끝] 시간 다 됨")
            return allres
        nxt = max(upcoming[0], now)
        wait = min((nxt - now).total_seconds() + 20, 15 * 60, (end - now).total_seconds())
        print(f"[대기] 다음 글 {upcoming[0].isoformat()} · {int(wait // 60)}분 뒤 다시 확인")
        time.sleep(max(wait, 30))


if __name__ == "__main__":
    w = os.environ.get("WATCH_MINUTES", "").strip()
    # 2026-11-16 중복 게시 사고: 앞 실행이 끝나길 기다린 예약 실행이 '대기 시작 때' 커밋을 받아 와서
    # 앞 실행이 방금 남긴 results를 못 보고 같은 글을 또 올렸다. 게시 전에 항상 최신 main을 받는다.
    _git("pull", "--rebase", "-q")
    results = watch(int(w)) if w.isdigit() and int(w) > 0 else run()
    sys.exit(1 if any(r["status"] == "failed" for r in results) else 0)
