#!/usr/bin/env python3
"""
高醫 Block 考古「詳解 PDF」→ 網站題庫 CSV（省額度版：只輸出摘要，不印 PDF 原文）

支援兩種表格格式（PyMuPDF find_tables）：
  1. 詳解格式：| 題號 | 題目+選項 |、| 答案 | ... |、| 詳解 | ... |、| 出處 | ... |
  2. 考卷格式：| 答案 | 題號 | 題目+選項 |（例：BM112 期末考題彙整）

用法：
  python3 tools/pdf_to_csv.py <pdf> <QuizName> [--skip-pages 2] [--dry-run]
  例：python3 tools/pdf_to_csv.py ~/Downloads/BM110.pdf Block10_110_Final

功能：
  - 自動拆題幹 / (A)~(D) 選項、解析答案字母（多選輸出 "B,C,D"）
  - 依「出處」推得 category / teacher，並優先對齊同 Block 既有 CSV 的科目名稱
  - 題目列中若有圖片，存成 quize_image/<QuizName>_<id>.jpg 並在題幹嵌入 raw URL
  - 印出摘要：題號缺漏、無題幹、答案異常、組合題、無共筆詳解的題號（可只針對這些補 AI 詳解）
"""
import argparse, csv, glob, os, re, sys
from collections import Counter

import fitz  # PyMuPDF

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_URL = "https://raw.githubusercontent.com/jimmy0922236561-cmd/my-quiz-website/main/quize_image/{name}"
FIELDS = ["id", "question", "option_a", "option_b", "option_c", "option_d",
          "correct_answer", "explanation", "category", "teacher", "ai_explanation"]
SAMPLE_MARKERS = ["Carnegie stage", "(題目)"]


# ---------------------------------------------------------------- 擷取
SECTION_RE = re.compile(r"^(.+?)\s+([\u4e00-\u9fff]{2,4})\s+\d+\s+\d+$")
HEADER_PREFIX = ("高雄醫學大學", "科目", "Block", "*注意")


def extract_raw(doc, skip_pages):
    qs, cur, field, section, mode = [], None, None, "", None
    for p_idx in range(skip_pages, len(doc)):
        page = doc[p_idx]
        for tab in sorted(page.find_tables().tables, key=lambda t: t.bbox[1]):
            rows = tab.extract()
            if any(m in (c or "") for r in rows for c in r for m in SAMPLE_MARKERS):
                continue
            for r_idx, row in enumerate(rows):
                cells = [(c or "").strip() for c in row]
                if len(cells) < 2:
                    continue
                k, v = cells[0], cells[1]
                if cells[0].startswith(HEADER_PREFIX):
                    continue
                rest = "\n".join(c for c in cells[2:] if c) if len(cells) >= 3 else ""
                # 考卷格式：答案 | 題號 | 題目（題目可能落在第 3 欄以後任一欄）
                if len(cells) >= 3 and cells[1].isdigit() and re.fullmatch(r"[A-D,、/ ]*", cells[0]):
                    if cur:
                        qs.append(cur)
                    cur = dict(id=cells[1], q=rest, ans=cells[0], exp="", src=section, page=p_idx,
                               bbox=tuple(tab.rows[r_idx].bbox))
                    field, mode = "q", "exam"
                    continue
                if not k and not v and rest and (mode == "exam" or SECTION_RE.match(re.sub(r"\s+", " ", rest))):
                    msec = SECTION_RE.match(re.sub(r"\s+", " ", rest))
                    if msec:
                        section = f"{msec.group(1)} {msec.group(2)}"
                        if cur:
                            qs.append(cur)
                            cur, field = None, None
                    elif cur and rest:
                        cur["q"] = (cur["q"] + "\n" + rest).strip()
                    continue
                if k.isdigit():
                    if cur:
                        qs.append(cur)
                    cur = dict(id=k, q=v, ans="", exp="", src="", page=p_idx,
                               bbox=tuple(tab.rows[r_idx].bbox))
                    field = "q"
                elif cur and k in ("答案", "詳解", "出處"):
                    field = {"答案": "ans", "詳解": "exp", "出處": "src"}[k]
                    cur[field] = v
                elif cur and field and not k:
                    extra = cells[2] if len(cells) >= 3 and not v else v
                    if extra:
                        cur[field] = (cur[field] + "\n" + extra).strip()
    if cur:
        qs.append(cur)
    return qs


# ---------------------------------------------------------------- 整理
def join_lines(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    out = lines[0]
    for ln in lines[1:]:
        if re.match(r"^(\(?\d+[\).、]|[a-eA-E][\).、]|\([甲乙丙丁戊]\)|[甲乙丙丁戊][、.]|"
                    r"(醫師|醫生|病患|病人|個案|家屬)[:：])", ln):
            out += "\n" + ln
        elif out[-1].isascii() and out[-1].isalnum() and ln[0].isascii() and ln[0].isalnum():
            out += " " + ln
        else:
            out += ln
    out = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", out)
    return out.strip()


def split_options(q_raw):
    q = re.sub(r"[（(]([A-D])[）)]", r"(\1)", q_raw)
    m = re.search(r"(?:^|\s)\(A\)\s*(.*?)\s+\(B\)\s*(.*?)\s+\(C\)\s*(.*?)\s+\(D\)\s*(.*)", q, re.S)
    if not m:
        return None
    return [join_lines(q[:m.start()])] + [join_lines(m.group(i)) for i in range(1, 5)]


def parse_answer(ans_raw):
    a = re.sub(r"[（(]([A-D])[）)]", r"(\1)", ans_raw).strip()
    m = re.match(r"^[\s(]*([A-D](?:[\s,、/()]+[A-D])*)(?=[\s).:：]|$)", a)
    if not m:
        return ""
    return ",".join(dict.fromkeys(re.findall(r"[A-D]", m.group(1))))


def load_known_categories(block):
    pairs = Counter()
    for p in glob.glob(os.path.join(REPO, "quizzes", f"{block}_*.csv")):
        with open(p, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                c, t = (r.get("category") or "").strip(), (r.get("teacher") or "").strip()
                if c:
                    pairs[(c, t)] += 1
    return pairs


def _norm(x):
    return re.sub(r"[與和及暨、，,：:\s－\-—]", "", x)


def map_source(src, known):
    s = re.sub(r"\s+", " ", src)
    s = re.sub(r"[（(]\s*ppt.*?[)）]", "", s, flags=re.I).strip()
    ns = _norm(s)
    # 1) 對齊既有科目：既有 category 去括號後的核心字串出現在出處裡
    best = None
    for (cat, teacher), n in known.items():
        core = _norm(re.sub(r"[（(].*?[)）]", "", cat))
        if core and (core in ns or (len(core) >= 4 and core[:4] in ns)):
            score = (len(core), teacher and teacher in s, n)
            if best is None or score > best[0]:
                best = (score, cat, teacher)
    teacher_guess = ""
    m = re.search(r"(?:^|\s)([\u4e00-\u9fff]{2,3})(?:老師|醫師)?(?:\s|$)", s)
    if m:
        teacher_guess = m.group(1)
    if best:
        _, cat, teacher = best
        if teacher_guess and teacher_guess in s and teacher_guess != teacher and teacher not in s:
            teacher = teacher_guess  # 同科目換老師
        return cat, teacher, True
    # 2) 退回：老師 = 2~3 字人名，科目 = 其餘文字
    cat = s.replace(teacher_guess, "").replace("老師", "").strip(" ，,")
    return cat or "未分類", teacher_guess, False


def save_question_image(doc, raw, quiz_name):
    if raw.get("bbox") is None:
        return ""
    page = doc[raw["page"]]
    x0, y0, x1, y1 = raw["bbox"]
    for im in page.get_image_info(xrefs=True):
        ib = im["bbox"]
        if ib[3] > y0 + 5 and ib[1] < y1 - 5 and im.get("xref"):
            pix = fitz.Pixmap(doc, im["xref"])
            if pix.n - pix.alpha >= 4 or pix.alpha:
                pix = fitz.Pixmap(fitz.csRGB, pix)
            name = f"{quiz_name}_{raw['id']}.jpg"
            os.makedirs(os.path.join(REPO, "quize_image"), exist_ok=True)
            pix.save(os.path.join(REPO, "quize_image", name), jpg_quality=88)
            return IMG_URL.format(name=name)
    return ""


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("quiz_name", help="例：Block10_110_Final / Block11_M112_Mid")
    ap.add_argument("--skip-pages", type=int, default=0, help="略過封面/排版說明頁數")
    ap.add_argument("--dry-run", action="store_true", help="只印摘要，不寫檔")
    args = ap.parse_args()

    doc = fitz.open(os.path.expanduser(args.pdf))
    block = args.quiz_name.split("_")[0]
    known = load_known_categories(block)
    raws = extract_raw(doc, args.skip_pages)

    rows, problems, unmatched, no_exp, combos = [], [], Counter(), [], []
    for r in raws:
        parts = split_options(r["q"])
        if not parts:
            problems.append(f"Q{r['id']} 無法拆出 (A)~(D)")
            continue
        stem, a, b, c, d = parts
        if len(stem) < 5:
            problems.append(f"Q{r['id']} 題幹缺漏（只有選項），需手動補")
        ans = parse_answer(r["ans"])
        if not ans:
            problems.append(f"Q{r['id']} 答案無法解析：{r['ans'][:30]!r}")
        if any(w in r["ans"] + r["exp"] for w in ("送分", "申覆", "皆給分")):
            problems.append(f"Q{r['id']} 有送分/申覆字樣，請人工確認")
        cat, teacher, ok = map_source(r["src"], known)
        if not ok:
            unmatched[(cat, teacher)] += 1
        img = save_question_image(doc, r, args.quiz_name) if not args.dry_run else ""
        if img:
            stem += "\n\n" + img
        if re.search(r"[1-5]\s*\+\s*[1-5]|[a-e]\s*\+\s*[a-e]|^[甲乙丙丁]{2,}$", " ".join([a, b, c, d])):
            combos.append(r["id"])
        exp = r["exp"].strip()
        if not exp:
            no_exp.append(r["id"])
        rows.append(dict(id=r["id"], question=stem, option_a=a, option_b=b, option_c=c, option_d=d,
                         correct_answer=ans, explanation=exp, category=cat, teacher=teacher,
                         ai_explanation=""))

    ids = sorted(int(x["id"]) for x in rows)
    print(f"== {args.quiz_name}: 擷取 {len(rows)} 題（PDF 共 {len(doc)} 頁）")
    if ids:
        miss = sorted(set(range(1, ids[-1] + 1)) - set(ids))
        print(f"題號 {ids[0]}~{ids[-1]}，缺漏：{miss or '無'}")
    print("科目分佈：")
    for (c, t), n in sorted(Counter((x["category"], x["teacher"]) for x in rows).items()):
        flag = "  ⚠新科目" if (c, t) in unmatched else ""
        print(f"  {c} | {t}: {n}{flag}")
    if combos:
        print(f"組合題（請確認題幹含子項）：{combos}")
    print(f"無共筆詳解：{len(no_exp)} 題 {no_exp}")
    for p in problems:
        print("⚠", p)

    if args.dry_run:
        return
    out = os.path.join(REPO, "quizzes", f"{args.quiz_name}.csv")
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"已寫入 {out}")


if __name__ == "__main__":
    sys.exit(main())
