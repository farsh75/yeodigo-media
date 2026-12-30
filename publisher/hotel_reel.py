"""호텔 릴스 조립: 장면(사진+3D 움직임) → 빠른 전환 → 라벨 → mp4.
spec 예: {"id":"demo","scenes":[{"src":"a.jpg","move":"rise","sec":2.5,"label":"..."}],"hook":"...","end":"...","disclosure":"..."}
"""
import json, os, subprocess, sys, tempfile
from pathlib import Path
import photo3d

FONT = str(Path(__file__).parent / "fonts" / "Pretendard-Bold.otf")
TRANS = ["zoomin", "smoothleft", "fadewhite", "smoothup", "circleopen"]

def esc(t):
    return t.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")

def label_filter(text, size, y, t0, t1, box=True):
    a = f"if(lt(t,{t0}),0,if(lt(t,{t0}+0.25),(t-{t0})/0.25,if(lt(t,{t1}-0.2),1,if(lt(t,{t1}),({t1}-t)/0.2,0))))"
    b = ":box=1:boxcolor=black@0.45:boxborderw=24" if box else ""
    return (f"drawtext=fontfile='{FONT}':text='{esc(text)}':fontsize={size}:fontcolor=white:alpha='{a}'"
            f":x=(w-text_w)/2:y={y}:shadowcolor=black@0.6:shadowx=0:shadowy=3{b}")

def build(spec, out):
    tmp = Path(tempfile.mkdtemp())
    sess = photo3d.load_model()
    clips, durs = [], []
    for i, s in enumerate(spec["scenes"]):
        p = tmp / f"s{i}.mp4"
        photo3d.render(s["src"], str(p), s.get("move", "push"), s.get("sec", 2.0), sess)
        clips.append(p); durs.append(s.get("sec", 2.0))
    td = 0.35
    inputs = sum([["-i", str(c)] for c in clips], [])
    fc, last, off = [], "[0:v]", 0.0
    starts = [0.0]
    for i in range(1, len(clips)):
        off += durs[i-1] - td
        starts.append(off)
        fc.append(f"{last}[{i}:v]xfade=transition={TRANS[(i-1) % len(TRANS)]}:duration={td}:offset={off:.3f}[x{i}]")
        last = f"[x{i}]"
    total = starts[-1] + durs[-1]
    texts = []
    if spec.get("hook"):
        texts.append(label_filter(spec["hook"], 66, "h*0.42", 0.15, durs[0] - 0.1))
    for i, s in enumerate(spec["scenes"]):
        if s.get("label") and not (i == 0 and spec.get("hook")):
            texts.append(label_filter(s["label"], 64, "h*0.70", starts[i] + 0.2, starts[i] + durs[i] - 0.15))
    if spec.get("end"):
        texts.append(label_filter(spec["end"], 60, "h*0.44", total - 1.8, total))
    if spec.get("disclosure"):
        texts.append(label_filter(spec["disclosure"], 30, "h*0.86", total - 1.8, total, box=False))
    if spec.get("tag"):
        texts.append(label_filter(spec["tag"], 28, "h*0.06", 0, total, box=False))
    fc.append(f"{last}{','.join(texts) or 'null'}[v]")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", ";".join(fc), "-map", "[v]",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out]
    subprocess.run(cmd, check=True)
    return total

if __name__ == "__main__":
    spec = json.load(open(sys.argv[1])); print(build(spec, sys.argv[2]))
