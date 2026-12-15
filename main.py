from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
import csv
import os
import glob
import re
from openai import OpenAI

app = FastAPI(title="醫學系 Block / 國考 分類題庫 API")

# 設定 CORS 跨域請求（確保 GitHub Pages 前端能正常呼叫）
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# -------------------------------------------------------------
# 🤖 OpenAI (ChatGPT) 初始化與資料模型
# -------------------------------------------------------------
OPENAI_KEY = os.getenv("OPENAI_API_KEY")
# 初始化 OpenAI Client（若有設定環境變數則自動帶入）
openai_client = OpenAI(api_key=OPENAI_KEY) if OPENAI_KEY else None

class AIChatRequest(BaseModel):
    message: str
    system_prompt: Optional[str] = None  # 接收前端傳來的自訂 System Prompt

class ExplanationUpdate(BaseModel):
    question_id: int
    explanation: str

# -------------------------------------------------------------
# 工具函式：檔案路徑與年份標籤解析
# -------------------------------------------------------------
def get_quizzes_dir():
    """動態取得 quizzes 資料夾路徑"""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    quizzes_dir = os.path.join(base_dir, "quizzes")
    if os.path.exists(quizzes_dir):
        return quizzes_dir
    return base_dir

def parse_year_label(quiz_name: str) -> str:
    """將檔名 (如 Block7_113_Mid) 轉為易讀年份標籤 (113年 期中考)"""
    if not quiz_name:
        return ""
    parts = quiz_name.split("_")
    if len(parts) >= 3:
        year = parts[1]
        exam_type = parts[2]
        exam_map = {
            "Mid": "期中考",
            "Final": "期末考",
            "Fir": "第一次國考",
            "Sec": "第二次國考"
        }
        if year.startswith("M"):
            return f"{year} {exam_map.get(exam_type, exam_type)}"
        return f"{year}年 {exam_map.get(exam_type, exam_type)}"
    return quiz_name

def read_questions_from_specific_csv(quiz_name: str):
    """讀取單一 CSV 檔案"""
    quizzes_dir = get_quizzes_dir()
    csv_path = os.path.join(quizzes_dir, f"{quiz_name}.csv")
    if not os.path.exists(csv_path):
        return None

    questions_list = []
    year_label = parse_year_label(quiz_name)

    with open(csv_path, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row.get("id") or str(row["id"]).strip() == "":
                continue
            try:
                # 兼容 correct_answer / answer / ans
                correct = row.get("correct_answer") or row.get("answer") or row.get("ans") or ""
                
                q_data = {
                    "id": row["id"].strip(),
                    "question": row.get("question", ""),
                    "option_a": row.get("option_a", ""),
                    "option_b": row.get("option_b", ""),
                    "option_c": row.get("option_c", ""),
                    "option_d": row.get("option_d", ""),
                    "correct_answer": correct.strip().upper(),
                    "explanation": row.get("explanation", ""),
                    "category": (row.get("category") or "未分類").strip(),
                    "teacher": (row.get("teacher") or "").strip(),
                    "year_label": year_label,
                    "quiz_name": quiz_name,
                    "ai_explanation": (row.get("ai_explanation") or "").strip(),
                    "image_url": (row.get("image_url") or "").strip()
                }
                questions_list.append(q_data)
            except Exception:
                continue
    return questions_list

def write_questions_to_csv(quiz_name: str, questions_list: list):
    """寫回筆記到 CSV，確保完整保留所有欄位"""
    quizzes_dir = get_quizzes_dir()
    csv_path = os.path.join(quizzes_dir, f"{quiz_name}.csv")
        
    fieldnames = [
        "id", "question", "option_a", "option_b", "option_c", "option_d",
        "correct_answer", "explanation", "category", "teacher", "ai_explanation", "image_url"
    ]
    
    with open(csv_path, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for q in questions_list:
            writer.writerow({
                "id": q.get("id", ""),
                "question": q.get("question", ""),
                "option_a": q.get("option_a", ""),
                "option_b": q.get("option_b", ""),
                "option_c": q.get("option_c", ""),
                "option_d": q.get("option_d", ""),
                "correct_answer": q.get("correct_answer", ""),
                "explanation": q.get("explanation", ""),
                "category": q.get("category", "未分類"),
                "teacher": q.get("teacher", ""),
                "ai_explanation": q.get("ai_explanation", ""),
                "image_url": q.get("image_url", "")
            })

# -------------------------------------------------------------
# 基礎狀態確認
# -------------------------------------------------------------
@app.get("/")
def home():
    return {"message": "醫學系考古題庫 API 伺服器正常運作中！"}

# -------------------------------------------------------------
# 🤖 0. AI 助教對話 API (GPT-4o-mini)
# -------------------------------------------------------------
@app.post("/api/ai_chat")
async def ai_chat(req: AIChatRequest):
    if not req.message or not req.message.strip():
        raise HTTPException(status_code=400, detail="問題內容不能為空")

    if not openai_client:
        raise HTTPException(status_code=500, detail="後端尚未設定 OPENAI_API_KEY 環境變數")

    try:
        # 若前端有傳入自訂 Prompt 就使用自訂，否則使用預設醫學導師角色
        system_instruction = req.system_prompt or (
            "你是一位頂尖的醫學教授與國考輔導主治醫師，負責為醫學生解答考古題。"
            "請以邏輯清晰、醫學機轉嚴謹的繁體中文回答，指出各選項對錯的核心機轉與臨床盲點。"
        )

        # 呼叫 GPT-4o-mini
        completion = openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": req.message}
            ],
            temperature=0.3  # 降低隨機度，使生理、病理、藥理等醫學機轉推論更穩定精準
        )

        reply_text = completion.choices[0].message.content
        return {"reply": reply_text}

    except Exception as e:
        print(f"OpenAI API 錯誤: {e}")
        return {"reply": f"AI 助教連線異常：{str(e)}"}

# -------------------------------------------------------------
# 1. 單一考卷 API
# -------------------------------------------------------------
@app.get("/api/questions/{quiz_name}")
async def get_questions(quiz_name: str, category: str = None):
    db_questions = read_questions_from_specific_csv(quiz_name)
    if db_questions is None:
        raise HTTPException(status_code=404, detail="找不到考卷")
    
    if category:
        return [q for q in db_questions if q["category"] == category]
    return db_questions

# 依課表上課先後自訂各 Block 科目排序（未列於清單的科目維持原順序/字典序排於後方）
BLOCK_CATEGORY_ORDER = {
    "Block11": [
        # --- 期中考範圍 (2026-12-14 ~ 2026-12-24) ---
        "血液生理學(I) (紅血球及白血球)",
        "血液病理學(II) (白血球及淋巴結疾病)",
        "血液生理學(II) (血小板、血型及輸血反應)",
        "血液病理學(I) (紅血球及凝血疾病)",
        "血液病理學實驗",
        "紅血球疾病(II) (溶血性貧血)",
        "貧血藥物",
        "凝血疾病治療藥物",
        "輸血醫學",
        "惡性淋巴瘤及多發性骨髓瘤",
        "紅血球疾病(I) (貧血概論、再生不良性貧血及營養性貧血)",
        "癌症標靶及免疫和細胞療法用藥",
        "白血球疾病(I) (白血球良性異常)",
        "白血球疾病(III) (慢性白血病及慢性骨髓增生疾病)",
        "造血幹細胞移植概論",
        "Clinical skills：血液及生化數值分析",
        "臨床技能：病史問診及理學檢查",
        "血液凝固疾病",
        # --- 期末考範圍 (2026-12-28 ~ 2027-01-07) ---
        "腫瘤病理個論(I)",
        "實驗室檢查要點：貧血疾病/凝血疾病/白血病",
        "癌症流行病學",
        "腫瘤診斷：影像診斷",
        "腫瘤診斷：核子醫學於腫瘤診斷之應用",
        "腫瘤病理個論(II)",
        "癌化機轉",
        "腫瘤治療學：抗癌藥理",
        "腫瘤微環境",
        "腫瘤分子病理學",
        "腫瘤診斷：腫瘤臨床診斷學及外科處理",
        "支持性療法：癌症復健",
        "腫瘤治療學：癌症之放射治療",
        "小兒腫瘤學",
        "腫瘤治療學：癌症藥物之開發與臨床試驗",
        "支持性療法：安寧照護",
    ],
}

def _sort_categories_for_block(block_name: str, categories: list, fallback_sort: bool = False) -> list:
    order = BLOCK_CATEGORY_ORDER.get(block_name)
    if not order:
        return sorted(categories) if fallback_sort else categories
    rank = {cat: idx for idx, cat in enumerate(order)}
    return sorted(categories, key=lambda c: (rank.get(c, len(order)), c if fallback_sort else 0))

@app.get("/api/categories/{quiz_name}")
def get_categories(quiz_name: str):
    db_questions = read_questions_from_specific_csv(quiz_name)
    if db_questions is None:
        raise HTTPException(status_code=404, detail="找不到考卷")
    
    categories = list(dict.fromkeys(
        q["category"] for q in db_questions if q.get("category") and q["category"] != "未分類"
    ))
    block_name = quiz_name.split("_")[0]
    return _sort_categories_for_block(block_name, categories, fallback_sort=False)

# -------------------------------------------------------------
# 2. 跨年度專題特訓 API
# -------------------------------------------------------------
@app.get("/api/block_categories/{block_name}")
def get_block_categories(block_name: str):
    """跨年度：取得指定 Block 在所有年份中出現過的不重複科目清單"""
    quizzes_dir = get_quizzes_dir()
    pattern = os.path.join(quizzes_dir, f"{block_name}_*.csv")
    csv_files = glob.glob(pattern)

    if not csv_files:
        return []

    categories = set()
    for file_path in csv_files:
        filename = os.path.basename(file_path).replace(".csv", "")
        questions = read_questions_from_specific_csv(filename)
        if questions:
            for q in questions:
                cat = q.get("category")
                if cat and cat != "未分類":
                    categories.add(cat)

    return _sort_categories_for_block(block_name, list(categories), fallback_sort=True)

@app.get("/api/block_questions/{block_name}")
def get_block_questions(block_name: str, category: str = None):
    """跨年度：彙整指定 Block 所有年份考卷的題目（支援單一科目篩選）"""
    quizzes_dir = get_quizzes_dir()
    pattern = os.path.join(quizzes_dir, f"{block_name}_*.csv")
    csv_files = sorted(glob.glob(pattern), reverse=True)  # 年份由新到舊

    if not csv_files:
        return []

    all_questions = []
    for file_path in csv_files:
        filename = os.path.basename(file_path).replace(".csv", "")
        questions = read_questions_from_specific_csv(filename)
        if not questions:
            continue

        for q in questions:
            if category and q.get("category") != category:
                continue
            
            # 跨卷合成唯一 ID，避免第 1 題題號衝突
            q_copy = dict(q)
            q_copy["id"] = f"{filename}_{q['id']}"
            all_questions.append(q_copy)

    return all_questions

# -------------------------------------------------------------
# 3. 提交與筆記更新
# -------------------------------------------------------------
@app.post("/api/explanation/{quiz_name}")
def update_question_explanation(quiz_name: str, data: ExplanationUpdate):
    db_questions = read_questions_from_specific_csv(quiz_name)
    if db_questions is None:
        raise HTTPException(status_code=404, detail="找不到考卷")
        
    found = False
    for q in db_questions:
        if str(q["id"]) == str(data.question_id):
            q["explanation"] = data.explanation 
            found = True
            break
            
    if not found:
        raise HTTPException(status_code=404, detail="找不到對應題目")
        
    write_questions_to_csv(quiz_name, db_questions)
    return {"status": "success", "message": "筆記已寫入 CSV！"}

# -------------------------------------------------------------
# 4. 動態考卷目錄與全文搜尋 API
# -------------------------------------------------------------
def _block_sort_key(block_name: str):
    """將 Block7, Block8... 依數字排序，其餘 (如 MED1, MED2) 排於後方"""
    m = re.match(r"^Block(\d+)$", block_name, re.I)
    if m:
        return (0, int(m.group(1)), block_name)
    return (1, 0, block_name)

@app.get("/api/catalog")
def get_catalog():
    """動態掃描 quizzes/*.csv，回傳各 Block 可用考卷清單與題數"""
    quizzes_dir = get_quizzes_dir()
    csv_files = glob.glob(os.path.join(quizzes_dir, "*.csv"))
    blocks: dict = {}

    for file_path in csv_files:
        quiz_name = os.path.basename(file_path).replace(".csv", "")
        parts = quiz_name.split("_")
        if len(parts) < 2:
            continue
        block_name = parts[0]
        year_code = "_".join(parts[1:])
        year_label = parse_year_label(quiz_name)
        questions = read_questions_from_specific_csv(quiz_name) or []

        blocks.setdefault(block_name, []).append({
            "quiz_name": quiz_name,
            "year_code": year_code,
            "year_label": year_label,
            "count": len(questions)
        })

    result = []
    for block_name in sorted(blocks.keys(), key=_block_sort_key):
        exams = sorted(blocks[block_name], key=lambda x: x["year_code"], reverse=True)
        result.append({
            "block": block_name,
            "total_questions": sum(e["count"] for e in exams),
            "exams": exams
        })

    return {"blocks": result}

@app.get("/api/search")
def search_questions(q: str = "", block: Optional[str] = None, limit: int = 80):
    """跨考卷關鍵字搜尋題目、選項、解析、科目或出題老師"""
    keyword = (q or "").strip().lower()
    if not keyword:
        return []

    quizzes_dir = get_quizzes_dir()
    pattern = f"{block}_*.csv" if block else "*.csv"
    csv_files = sorted(glob.glob(os.path.join(quizzes_dir, pattern)), reverse=True)
    matches = []

    for file_path in csv_files:
        filename = os.path.basename(file_path).replace(".csv", "")
        questions = read_questions_from_specific_csv(filename)
        if not questions:
            continue

        for item in questions:
            haystack = " ".join([
                item.get("question", ""),
                item.get("option_a", ""),
                item.get("option_b", ""),
                item.get("option_c", ""),
                item.get("option_d", ""),
                item.get("explanation", ""),
                item.get("ai_explanation", ""),
                item.get("category", ""),
                item.get("teacher", ""),
            ]).lower()
            if keyword in haystack:
                q_copy = dict(item)
                q_copy["id"] = f"{filename}_{item['id']}"
                matches.append(q_copy)
                if len(matches) >= limit:
                    return matches

    return matches
