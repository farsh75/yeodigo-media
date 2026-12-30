"""호텔 릴스 조립 v2 (실제 인기 호텔 쇼츠 레이아웃 반영)
- 검은 배경 + 위쪽 고정 제목 2줄(둘째 줄 노란색, 영상 내내 고정)
- 가운데 4:5 영상 박스, 장면은 걷는 듯 일정한 전진 움직임 3초 안팎, 전환은 거의 컷
- 영상 박스 아래 자막(설명), 맨 아래 출처·대가성 문구
spec: {"title":["1줄","2줄(노랑)"],"scenes":[{"src","move","sec","caption"}],"end","disclosure","tag"}
"""
import json, subprocess, sys, tempfile
from pathlib import Path
import photo3d

FONT = str(Path(__file__).parent / "fonts" / "Pretendard-Bold.otf")
FW, FH = 1080, 1920
BW, BH = 1080, 1350           # 4:5 영상 박스
BY = 330                      # 박스 위치(위 제목 공간)

def esc(t):
    return t.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")

def txt(text, size, y, color="white", t0=None, t1=None, box=False):
    a = "1" if t0 is None else f"if(lt(t,{t0}),0,if(lt(t,{t0}+0.15),(t-{t0})/0.15,if(lt(t,{t1}-0.1),1,if(lt(t,{t1}),({t1}-t)/0.1,0))))"
    b = ":box=1:boxcolor=black@0.55:boxborderw=18" if box else ""
    return (f"drawtext=fontfile='{FONT}':text='{esc(text)}':fontsize={size}:fontcolor={color}:alpha='{a}'"
            f":x=(w-text_w)/2:y={y}{b}")

def build(spec, out):
    if spec.get("layout", "reels") == "reels":
        return build_reels(spec, out)
    tmp = Path(tempfile.mkdtemp())
    photo3d.set_size(BW, BH)
    sess = photo3d.load_model()
    clips, durs = [], []
    for i, s in enumerate(spec["scenes"]):
        p = tmp / f"s{i}.mp4"
        photo3d.render(s["src"], str(p), s.get("move", "walk"), s.get("sec", 3.0), sess)
        clips.append(p); durs.append(s.get("sec", 3.0))
    td = 0.08
    inputs = sum([["-i", str(c)] for c in clips], [])
    fc, last, off, starts = [], "[0:v]", 0.0, [0.0]
    for i in range(1, len(clips)):
        off += durs[i-1] - td; starts.append(off)
        fc.append(f"{last}[{i}:v]xfade=transition=fade:duration={td}:offset={off:.3f}[x{i}]"); last = f"[x{i}]"
    total = starts[-1] + durs[-1]
    fc.append(f"color=c=black:s={FW}x{FH}:r=30:d={total:.3f}[bg]")
    fc.append(f"[bg]{last}overlay=0:{BY}:shortest=1[ov]")
    t = []
    title = spec.get("title", [])
    if title: t.append(txt(title[0], 76, 90))
    if len(title) > 1: t.append(txt(title[1], 76, 190, color="0xFFD84D"))
    cy = BY + BH + 50
    for i, s in enumerate(spec["scenes"]):
        if s.get("caption"):
            t.append(txt(s["caption"], 46, cy, t0=starts[i] + 0.1, t1=starts[i] + durs[i] - 0.05))
    if spec.get("end"):
        t.append(txt(spec["end"], 54, BY + BH // 2 - 30, color="0xFFD84D", t0=total - 1.6, t1=total, box=True))
    if spec.get("disclosure"): t.append(txt(spec["disclosure"], 28, FH - 120, color="0xBBBBBB"))
    if spec.get("tag"): t.append(txt(spec["tag"], 26, FH - 75, color="0x888888"))
    fc.append(f"[ov]{','.join(t) or 'null'}[v]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[v]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], check=True)
    return total

def build_reels(spec, out):
    """릴스형: 9:16 전체 화면, 걷는 듯한 연속 전진, 작은 흰 자막 한 줄, 따뜻한 색감, 거의 컷 전환."""
    tmp = Path(tempfile.mkdtemp())
    photo3d.set_size(FW, FH)
    sess = photo3d.load_model()
    clips, durs = [], []
    for i, s in enumerate(spec["scenes"]):
        p = tmp / f"s{i}.mp4"
        photo3d.render(s["src"], str(p), s.get("move", "walk"), s.get("sec", 3.0), sess)
        clips.append(p); durs.append(s.get("sec", 3.0))
    td = 0.10
    inputs = sum([["-i", str(c)] for c in clips], [])
    fc, last, off, starts = [], "[0:v]", 0.0, [0.0]
    for i in range(1, len(clips)):
        off += durs[i-1] - td; starts.append(off)
        fc.append(f"{last}[{i}:v]xfade=transition=fade:duration={td}:offset={off:.3f}[x{i}]"); last = f"[x{i}]"
    total = starts[-1] + durs[-1]
    t = []
    def cap(text, t0, t1, y="h*0.72", size=44):
        a = f"if(lt(t,{t0}),0,if(lt(t,{t0}+0.2),(t-{t0})/0.2,if(lt(t,{t1}-0.15),1,if(lt(t,{t1}),({t1}-t)/0.15,0))))"
        return (f"drawtext=fontfile='{FONT}':text='{esc(text)}':fontsize={size}:fontcolor=white:alpha='{a}'"
                f":x=(w-text_w)/2:y={y}:shadowcolor=black@0.7:shadowx=0:shadowy=2:borderw=1:bordercolor=black@0.25")
    if spec.get("pov"): t.append(cap(spec["pov"], 0.1, durs[0] - 0.1, y="h*0.40", size=52))
    for i, s in enumerate(spec["scenes"]):
        if s.get("caption") and not (i == 0 and spec.get("pov")):
            t.append(cap(s["caption"], starts[i] + 0.15, starts[i] + durs[i] - 0.05))
    if spec.get("end"): t.append(cap(spec["end"], total - 1.6, total, y="h*0.45", size=54))
    if spec.get("disclosure"): t.append(cap(spec["disclosure"], total - 1.6, total, y="h*0.84", size=26))
    if spec.get("tag"): t.append(cap(spec["tag"], 0, total, y="h*0.05", size=24))
    fc.append(f"{last}{','.join(t) or 'null'}[v]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[v]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out], check=True)
    return total

if __name__ == "__main__":
    print(build(json.load(open(sys.argv[1])), sys.argv[2]))
