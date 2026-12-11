"""把真人课堂记录表汇总成答辩能用的数字。

用法：
    python tools/eval_aggregate.py docs/评测/数据记录模板.csv
输出：
    - 控制台 Markdown
    - 同目录下 真人汇总.md（若给了 --out 则写到指定路径）
"""
from __future__ import annotations

import argparse
import csv
import statistics
from pathlib import Path

REQUIRED = ["participant_id", "ref_chars", "error_chars", "key_hits", "key_total",
            "tlx_mental", "tlx_physical", "tlx_temporal", "tlx_performance",
            "tlx_effort", "tlx_frustration"]
TLX = ["tlx_mental", "tlx_physical", "tlx_temporal", "tlx_performance", "tlx_effort", "tlx_frustration"]


def num(row: dict, key: str) -> float:
    try:
        return float((row.get(key) or "0").strip())
    except ValueError:
        return 0.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    path = Path(args.csv_path)
    rows = list(csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()))
    missing = [k for k in REQUIRED if rows and k not in rows[0]]
    if missing:
        print(f"缺少字段：{missing}")
        return 1

    valid = [r for r in rows if num(r, "ref_chars") > 0]
    if not valid:
        print("还没有有效数据：ref_chars 都是 0。先按评测方案采集真人数据，再来跑这个脚本。")
        return 0

    per = []
    for r in valid:
        ref = num(r, "ref_chars")
        err = num(r, "error_chars")
        tlx = sum(num(r, k) for k in TLX) / len(TLX)
        per.append({
            "id": r["participant_id"].strip() or "?",
            "cer": err / ref if ref else 0,
            "key_rate": num(r, "key_hits") / max(1, num(r, "key_total")),
            "tlx": tlx,
        })

    total_ref = sum(num(r, "ref_chars") for r in valid)
    total_err = sum(num(r, "error_chars") for r in valid)
    lines = [
        "# 真人课堂评测汇总",
        "",
        f"- 有效样本：{len(valid)} 人",
        f"- 加权 CER：{total_err / total_ref:.2%}（{int(total_err)} / {int(total_ref)} 字）",
        f"- 关键信息完整率：{statistics.mean(p['key_rate'] for p in per):.1%}",
        f"- 认知负荷 Raw TLX：{statistics.mean(p['tlx'] for p in per):.1f} / 100",
        "",
        "| 编号 | CER | 关键信息 | TLX |",
        "| --- | --- | --- | --- |",
    ]
    for p in per:
        lines.append(f"| {p['id']} | {p['cer']:.2%} | {p['key_rate']:.0%} | {p['tlx']:.0f} |")

    cer_ok = sum(1 for p in per if p["cer"] <= 0.05)
    key_ok = sum(1 for p in per if p["key_rate"] >= 0.8)
    lines += [
        "",
        f"- CER ≤ 5%：{cer_ok}/{len(per)} 人",
        f"- 关键信息 ≥ 80%：{key_ok}/{len(per)} 人",
        "",
        "> 达标线按评测方案：至少 4/5 人 CER ≤ 5%、关键信息 ≥ 8/10；未达标要在报告里写明失败类型。",
    ]
    text = "\n".join(lines)
    print(text)

    out = Path(args.out) if args.out else path.parent / "真人汇总.md"
    out.write_text(text, encoding="utf-8")
    print(f"\n[写入] {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
