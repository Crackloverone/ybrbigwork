from pathlib import Path

root = Path(__file__).resolve().parent.parent
part = (root / "web" / "assets" / "teacher_voice.js").read_text(encoding="utf-8")
part = part.replace("  el('liveHint') || null;\n", "")
target = root / "web" / "assets" / "teacher.js"
text = target.read_text(encoding="utf-8")
marker = "语音交互前端：麦克风自检"
if marker in text:
    print("already appended")
else:
    target.write_text(text.rstrip() + "\n\n" + part, encoding="utf-8")
    print("appended", len(part))
( root / "web" / "assets" / "teacher_voice.js" ).unlink(missing_ok=True)
