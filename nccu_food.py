# ===== 第一段：匯入工具 =====
import streamlit as st
import pandas as pd
from pathlib import Path
import random
import time
import sqlite3
from datetime import datetime, timezone, timedelta

# Plotly 用來畫統計圖表；還沒安裝的話，其他功能照常可以用
try:
    import plotly.express as px
except ImportError:
    px = None

# Folium 用來畫互動地圖；還沒安裝的話，其他功能照常可以用
try:
    import folium
    from streamlit_folium import st_folium
except ImportError:
    folium = None

# ===== 第二段：基本設定（之後要改名稱、加欄位都改這裡）=====
APP_NAME = "NCCU 美食雷達"
CSV_PATH = Path(__file__).parent / "restaurants.csv"
DB_PATH = Path(__file__).parent / "nccu_food.db"     # 收藏和評分存在這個資料庫檔案

# 一定要有的欄位（少了就不能跑）
REQUIRED_COLUMNS = ["店名", "Google評分", "食物類型", "步行分鐘", "價位"]

# 選填欄位（有資料就用，空白也能跑）
OPTIONAL_COLUMNS = ["地址", "營業時間", "公休日", "素食", "外帶",
                    "緯度", "經度", "資料來源", "更新日期", "Google地圖連結"]

# 要當成「數字」處理的欄位
NUMBER_COLUMNS = ["Google評分", "步行分鐘", "緯度", "經度"]

# 價位文字 → 價格上限（元）
PRICE_MAX = {"100以下": 100, "100~200": 200, "200以上": 300}

# 表格要顯示的欄位
SHOW_COLUMNS = ["店名", "Google評分", "食物類型", "步行分鐘", "價位", "價格上限"]

# 推薦公式的權重（規劃書：P 價格、C 料理、D 步行、R 評價；候餐 W 已移除）
WEIGHTS = {"P": 0.30, "C": 0.25, "D": 0.20, "R": 0.15}

# 個人化加減分（數字越大，你的評分和收藏影響越大）
RATING_BONUS = 10     # 評過的店：以 3 星為基準，每多 1 星加 10 分、每少 1 星扣 10 分
FAV_BONUS = 10        # 收藏過的店加幾分

# 台灣時區（UTC+8）：雲端主機用的是世界標準時間，所以要自己換成台灣時間
TAIPEI_TZ = timezone(timedelta(hours=8))

# 星期幾（公休日欄位用的寫法），順序跟 Python 一樣：0 是星期一
WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"]

# 表格裡沒有資料的格子要顯示什麼
NO_DATA_TEXT = "—"

# 統計圖表的長條顏色
BAR_COLOR = "#257de0"

# 下課吃什麼：固定的時間估計（分鐘），組員決定後改這裡
WAIT_MIN = 10     # 候餐
MEAL_MIN = 20     # 用餐
BUFFER_MIN = 5    # 緩衝（規劃書：預留 5 分鐘）

# 扭蛋機的圖片資料夾，以及扭蛋顏色（emoji → 圖片檔名用的英文）
GACHA_DIR = Path(__file__).parent / "images" / "gacha"
CAPSULE_COLORS = {"🔴": "red", "🟠": "orange", "🟡": "yellow",
                  "🟢": "green", "🔵": "blue", "🟣": "purple"}
CAPSULES = list(CAPSULE_COLORS.keys())

st.set_page_config(page_title=APP_NAME, page_icon="🍜", layout="wide")


# ===== 第三段：讀取並整理資料的函式 =====
@st.cache_data
def load_data(path, modified_time):
    # modified_time 是 CSV 最後修改的時間：檔案一改，就會重新讀取，不會用到舊的快取
    # 3-1 讀檔（兩種中文編碼都試試看）
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        df = pd.read_csv(path, encoding="cp950")

    # 3-2 欄位名稱去掉前後多餘的空白
    df.columns = df.columns.str.strip()

    # 3-3 檢查必要欄位有沒有少
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError("CSV 缺少必要欄位：" + "、".join(missing))

    # 3-4 組員還沒補的欄位，先建一個空白欄
    for col in OPTIONAL_COLUMNS:
        if col not in df.columns:
            df[col] = None

    # 3-5 刪掉沒有店名的列、去掉店名空白、刪掉重複的店
    df = df.dropna(subset=["店名"])
    df["店名"] = df["店名"].astype(str).str.strip()
    df = df.drop_duplicates(subset="店名", keep="first")

    # 3-6 把數字欄位轉成真正的數字（看不懂的變成空值）
    for col in NUMBER_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # 3-7 價位 → 價格上限
    df["價位"] = df["價位"].astype(str).str.strip().str.replace("～", "~")
    df["價格上限"] = df["價位"].map(PRICE_MAX)

    return df.reset_index(drop=True)


# ===== 第三之二段：營業時間的函式 =====
def taipei_now():
    # 不管程式在哪台電腦上跑，都回傳「台灣現在的時間」
    return datetime.now(TAIPEI_TZ).replace(tzinfo=None)


def parse_hours(text):
    # 把 "11:00-14:00/17:00-19:00" 變成 [(660, 840), (1020, 1140)]
    # 數字是「從半夜 0 點開始算的第幾分鐘」，例如 11:00 = 11 × 60 = 660
    segments = []
    for part in str(text).split("/"):
        part = part.strip()
        if "-" not in part:
            continue
        start_text, end_text = part.split("-", 1)
        try:
            start_h, start_m = start_text.split(":")
            end_h, end_m = end_text.split(":")
            start = int(start_h) * 60 + int(start_m)
            end = int(end_h) * 60 + int(end_m)
        except ValueError:
            continue    # 格式看不懂的這一段就跳過
        if end <= start:
            end = end + 24 * 60    # 例如 17:00-01:00，結束時間其實是隔天
        segments.append((start, end))
    return segments


def is_open(hours_text, closed_text, day, minute, duration=0):
    # 檢查「星期 day 的第 minute 分鐘到店，待 duration 分鐘」這段時間有沒有營業
    # 回傳 True（有營業）、False（沒營業）、None（不知道）
    if pd.isna(hours_text):
        return None
    segments = parse_hours(hours_text)
    if len(segments) == 0:
        return None

    if pd.isna(closed_text):
        closed_days = []
    else:
        closed_days = str(closed_text).split("/")
    today = WEEKDAYS[day]
    yesterday = WEEKDAYS[(day - 1) % 7]

    for start, end in segments:
        # 情況 1：今天的營業時段
        if today not in closed_days and start <= minute and minute + duration <= end:
            return True
        # 情況 2：昨天開到半夜、跨過 0 點的時段（例如凌晨 00:30 還在營業）
        late = minute + 24 * 60
        if end > 24 * 60 and yesterday not in closed_days and start <= late and late + duration <= end:
            return True
    return False


def open_mask(data, day, minute, duration):
    # 一間一間檢查：從出發時間走到店（加上步行分鐘），能不能待 duration 分鐘
    results = []
    for _, row in data.iterrows():
        arrive_day = day
        arrive = minute + int(row["步行分鐘"])
        if arrive >= 24 * 60:       # 走到店已經過了半夜，就算隔天
            arrive = arrive - 24 * 60
            arrive_day = (day + 1) % 7
        results.append(is_open(row["營業時間"], row["公休日"], arrive_day, arrive, duration) is True)
    return pd.Series(results, index=data.index)


# ===== 第四段：篩選餐廳的函式 =====
def filter_restaurants(data, budget, cuisines, max_walk, need_veg, need_takeout,
                       need_open=False, go_day=0, go_minute=0):
    # 4-1 把每個條件分別算出來，存進字典
    conditions = {}
    conditions[f"價格上限 ≤ {budget} 元"] = data["價格上限"] <= budget
    conditions[f"步行 ≤ {max_walk} 分鐘"] = data["步行分鐘"] <= max_walk

    if len(cuisines) > 0:
        conditions["料理是：" + "、".join(cuisines)] = data["食物類型"].isin(cuisines)
    if need_veg:
        conditions["有素食"] = data["素食"] == "是"
    if need_takeout:
        conditions["可外帶"] = data["外帶"] == "是"
    if need_open:
        go_text = f"星期{WEEKDAYS[go_day]} {go_minute // 60:02d}:{go_minute % 60:02d}"
        conditions[f"{go_text} 出發，吃完前都有營業"] = open_mask(
            data, go_day, go_minute, WAIT_MIN + MEAL_MIN)

    # 4-2 全部條件都符合，才留下來
    keep = pd.Series(True, index=data.index)
    for mask in conditions.values():
        keep = keep & mask

    return data[keep], conditions


# ===== 第五段：推薦分數的函式 =====
def cuisine_score(food_type, liked, acceptable):
    # 5-1 料理偏好分數 C：喜歡 100、可接受 60、其他 0
    if food_type in liked:
        return 100
    elif food_type in acceptable:
        return 60
    else:
        return 0


def score_restaurants(data, budget, liked, acceptable):
    data = data.copy()

    # 5-2 算出每一項的 0～100 分
    data["P"] = (100 * (1 - data["價格上限"] / budget)).clip(lower=0)
    data["D"] = (100 * (1 - data["步行分鐘"] / 20)).clip(lower=0)
    data["R"] = data["Google評分"] / 5 * 100

    # 5-3 有選料理偏好才算 C，沒選就不計分
    if len(liked) + len(acceptable) > 0:
        data["C"] = data["食物類型"].apply(cuisine_score, args=(liked, acceptable))
        used = ["P", "C", "D", "R"]
    else:
        data["C"] = None
        used = ["P", "D", "R"]

    # 5-4 加權平均：分數 × 權重加總，再除以「有用到的權重總和」（正規化）
    total = 0
    weight_sum = 0
    for key in used:
        has_value = data[key].notna()
        total = total + data[key].fillna(0) * WEIGHTS[key]
        weight_sum = weight_sum + has_value * WEIGHTS[key]
    data["推薦分數"] = (total / weight_sum).round(1)

    # 5-5 排序：分數高的在前；同分比評分，再同分比誰比較近
    data = data.sort_values(["推薦分數", "Google評分", "步行分鐘"],
                            ascending=[False, False, True])
    return data, used


def make_reasons(row, liked, acceptable, budget):
    # 5-6 依每間店的特色，組出推薦原因
    reasons = []
    if row["食物類型"] in liked:
        reasons.append(f"是你喜歡的{row['食物類型']}")
    elif row["食物類型"] in acceptable:
        reasons.append(f"是你可以接受的{row['食物類型']}")
    if row["步行分鐘"] <= 3:
        reasons.append(f"離校門只要走 {int(row['步行分鐘'])} 分鐘")
    if row["Google評分"] >= 4.5:
        reasons.append(f"Google 評分高達 {row['Google評分']}")
    if row["價格上限"] <= budget / 2:
        reasons.append(f"價格上限 {int(row['價格上限'])} 元，預算很充裕")
    if len(reasons) == 0:
        reasons.append("各方面條件平均")
    return "、".join(reasons)


def add_personal_bonus(data, ratings, favorites):
    # 5-7 依照「你對這間店的評分」和「有沒有收藏」幫推薦分數加減分
    data = data.copy()
    bonuses = []
    notes = []
    for _, row in data.iterrows():
        bonus = 0
        note = []
        if row["店名"] in ratings:
            # 評過這間店：5 星 +20、4 星 +10、3 星 0、2 星 -10、1 星 -20
            stars = ratings[row["店名"]]
            bonus = bonus + (stars - 3) * RATING_BONUS
            note.append(f"你給過 {stars} 顆星")
        if row["店名"] in favorites:
            bonus = bonus + FAV_BONUS
            note.append("你收藏過")
        bonuses.append(bonus)
        notes.append("、".join(note))

    data["個人化"] = bonuses
    data["個人化說明"] = notes
    data["推薦分數"] = (data["推薦分數"] + data["個人化"]).clip(0, 100).round(1)
    data = data.sort_values(["推薦分數", "Google評分", "步行分鐘"],
                            ascending=[False, False, True])
    return data


# ===== 第五之二段：資料庫（收藏與評分）的函式 =====
def init_db():
    # 建立兩張表：favorites 存收藏、ratings 存評分（已經有就不會重建）
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            user TEXT, restaurant TEXT, created_at TEXT,
            PRIMARY KEY (user, restaurant)
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS ratings (
            user TEXT, restaurant TEXT,
            stars INTEGER CHECK (stars BETWEEN 1 AND 5),
            updated_at TEXT,
            PRIMARY KEY (user, restaurant)
        )""")
    conn.commit()
    conn.close()


def now_text():
    return taipei_now().strftime("%Y-%m-%d %H:%M")


def add_favorite(user, restaurant):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR IGNORE INTO favorites VALUES (?, ?, ?)",
                 (user, restaurant, now_text()))
    conn.commit()
    conn.close()


def remove_favorite(user, restaurant):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM favorites WHERE user = ? AND restaurant = ?",
                 (user, restaurant))
    conn.commit()
    conn.close()


def get_favorites(user):
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT restaurant FROM favorites WHERE user = ? "
                        "ORDER BY created_at DESC", (user,)).fetchall()
    conn.close()
    return [r[0] for r in rows]


def set_rating(user, restaurant, stars):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("INSERT OR REPLACE INTO ratings VALUES (?, ?, ?, ?)",
                 (user, restaurant, stars, now_text()))
    conn.commit()
    conn.close()


def get_ratings(user):
    # 回傳字典：{店名: 星數}
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT restaurant, stars FROM ratings WHERE user = ?",
                        (user,)).fetchall()
    conn.close()
    return {r[0]: r[1] for r in rows}


def clear_user(user):
    conn = sqlite3.connect(DB_PATH)
    conn.execute("DELETE FROM favorites WHERE user = ?", (user,))
    conn.execute("DELETE FROM ratings WHERE user = ?", (user,))
    conn.commit()
    conn.close()


# ===== 第六段：網頁標題 =====
st.title(f"🍜 {APP_NAME}")
st.caption("政大周邊餐廳推薦系統")

# ===== 第七段：呼叫函式讀資料（出錯就顯示原因）=====
try:
    df = load_data(CSV_PATH, CSV_PATH.stat().st_mtime)
except FileNotFoundError:
    st.error(f"找不到資料檔：{CSV_PATH}，請確認檔名和位置是否正確。")
    st.stop()
except (pd.errors.EmptyDataError, pd.errors.ParserError):
    st.error("資料檔是空的，或格式有問題（例如逗號數量不對），請用 Excel 打開檢查。")
    st.stop()
except ValueError as e:
    st.error(str(e))
    st.stop()

if len(df) == 0:
    st.error("資料檔裡沒有任何餐廳，請確認 restaurants.csv 的內容。")
    st.stop()

# 資料庫打不開的話，只關掉收藏評分和個人化，其他功能照常
try:
    init_db()
    db_ok = True
except sqlite3.Error as e:
    db_ok = False
    st.warning(f"⚠️ 收藏評分的資料庫開啟失敗（{e}），這次先不能用收藏評分功能。")

# ===== 第八段：側邊欄（篩選條件）=====
with st.sidebar:
    st.header("🔍 篩選條件")

    budget = st.number_input("💰 每人預算上限（元）",
                             min_value=1, max_value=2000, value=200, step=10)

    all_cuisines = sorted(df["食物類型"].dropna().unique())
    liked = st.multiselect("😍 喜歡的料理", all_cuisines)
    acceptable = st.multiselect("🙂 可以接受的料理", all_cuisines)
    st.caption("兩個都不選＝什麼料理都可以；兩邊都選的算「喜歡」")

    max_walk = st.slider("🚶 最多走幾分鐘（從校門算）",
                         min_value=1, max_value=20, value=10)

    veg_ready = df["素食"].notna().any()
    takeout_ready = df["外帶"].notna().any()
    need_veg = st.checkbox("🥬 只要有素食的店", disabled=not veg_ready,
                           help=None if veg_ready else "素食資料補齊後開放")
    need_takeout = st.checkbox("🥡 只要可外帶的店", disabled=not takeout_ready,
                               help=None if takeout_ready else "外帶資料補齊後開放")

    hours_ready = df["營業時間"].notna().any()
    need_open = st.checkbox("🕒 只看有營業的店", disabled=not hours_ready,
                            help=None if hours_ready else "營業時間資料補齊後開放")
    now = taipei_now()
    go_day = now.weekday()
    go_minute = now.hour * 60 + now.minute
    if need_open:
        when = st.radio("什麼時候出發？", ["現在", "指定時間"], horizontal=True)
        if when == "指定時間":
            go_day = st.selectbox("星期", list(range(7)), index=go_day,
                                  format_func=lambda d: "星期" + WEEKDAYS[d])
            go_clock = st.time_input("時間", value=now.replace(hour=12, minute=0).time())
            go_minute = go_clock.hour * 60 + go_clock.minute
        st.caption(f"會確認走到店之後，候餐加用餐約 {WAIT_MIN + MEAL_MIN} 分鐘內都有營業。")

    st.divider()
    st.header("🙋 我的代號")
    user = st.text_input("匿名代號（收藏、評分用）", placeholder="例如：愛吃麵的貓",
                         max_chars=20).strip()
    st.caption("請取一個暱稱就好，不要輸入真實姓名或學號。")
    use_personal = st.toggle("💖 推薦時參考我的評分和收藏", value=True,
                             disabled=(user == ""))

# 喜歡 + 可接受 合在一起，就是要篩選的料理（用 set 去掉重複的）
chosen_cuisines = sorted(set(liked) | set(acceptable))

candidates, conditions = filter_restaurants(
    df, budget, chosen_cuisines, max_walk, need_veg, need_takeout,
    need_open, go_day, go_minute)

# 有輸入代號、而且打開開關，才讀取個人評分和收藏
personal_on = (user != "") and use_personal and db_ok
if personal_on:
    my_ratings_all = get_ratings(user)
    my_favs_all = get_favorites(user)

# ===== 第九段：建立分頁 =====
(tab_recommend, tab_map, tab_wheel, tab_break, tab_group,
 tab_favorite, tab_stats, tab_all) = st.tabs([
    "🏆 推薦前五名",
    "🗺️ 美食地圖",
    "🎰 美食扭蛋機",
    "⏰ 下課吃什麼",
    "👥 多人聚餐",
    "⭐ 收藏評分",
    "📊 統計圖表",
    "📋 全部餐廳",
])

# ===== 第十段：推薦分頁 =====
with tab_recommend:
    st.subheader("🏆 推薦前五名")

    if len(candidates) == 0:
        st.error("😢 沒有餐廳符合所有條件")
        st.write("每個條件「單獨」來看，各有幾間符合：")
        for name, mask in conditions.items():
            st.write(f"- {name}：{mask.sum()} 間")
        st.info("💡 可以試試看：多選幾種料理、把步行時間調長一點，或換一個出發時間。")
    else:
        ranked, used = score_restaurants(candidates, budget, liked, acceptable)
        if personal_on:
            ranked = add_personal_bonus(ranked, my_ratings_all, my_favs_all)
        top5 = ranked.head(5)

        st.success(f"符合條件的餐廳共 **{len(candidates)}** 間，以下是推薦分數最高的 {len(top5)} 間")

        # 10-1 一間一間做成卡片
        rank = 1
        for _, row in top5.iterrows():
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    st.markdown(f"### {rank}. {row['店名']}")
                    st.write(f"{row['食物類型']}｜步行 {int(row['步行分鐘'])} 分鐘｜"
                             f"價位 {row['價位']}｜Google 評分 {row['Google評分']}")
                    st.write("👍 " + make_reasons(row, liked, acceptable, budget))
                    if personal_on and row["個人化說明"] != "":
                        st.write("💖 " + row["個人化說明"])
                    if pd.notna(row["營業時間"]):
                        status = is_open(row["營業時間"], row["公休日"],
                                         now.weekday(), now.hour * 60 + now.minute)
                        if status is True:
                            status_text = "🟢 現在營業中"
                        elif status is False:
                            status_text = "🔴 現在沒營業"
                        else:
                            status_text = "⚪ 營業時間格式看不懂"
                        st.caption(f"{status_text}｜🕒 營業時間：{row['營業時間']}｜公休：{row['公休日']}")
                with right:
                    if personal_on and row["個人化"] != 0:
                        st.metric("推薦分數", row["推薦分數"], delta=row["個人化"])
                    else:
                        st.metric("推薦分數", row["推薦分數"])
                    if pd.notna(row["Google地圖連結"]):
                        st.link_button("📍 地圖", row["Google地圖連結"])
            rank = rank + 1

        # 10-2 說明這次用了哪些項目計分
        st.caption("※ 推薦分數 = 價格 P、料理 C、步行 D、評價 R 的加權平均（0～100 分）。"
                   "候餐時間不計分，權重已重新正規化。")
        if "C" not in used:
            st.caption("※ 你沒有選料理偏好，所以這次料理 C 不計分。")
        if personal_on:
            st.caption(f"※ 💖 已參考你的評分和收藏：以 3 顆星為基準，評過的店每多（少）1 顆星"
                       f"加（減）{RATING_BONUS} 分，收藏的店加 {FAV_BONUS} 分。")
        st.caption("※ 評分來源：Google 評分")

        # 10-3 想看細節的人可以點開完整排名
        with st.expander("📊 看全部排名和各項分數"):
            detail_cols = ["店名", "推薦分數", "P", "C", "D", "R"]
            if personal_on:
                detail_cols = detail_cols + ["個人化"]
            st.dataframe(ranked[detail_cols], hide_index=True, width="stretch")

# ===== 第十段之二：美食地圖分頁 =====
with tab_map:
    st.subheader("🗺️ 美食地圖")
    st.write("地圖上會標出**符合側邊欄條件**的餐廳，🔴 紅色是推薦前五名。點一下標記可以看詳細資料。")

    if folium is None:
        st.warning("還沒安裝地圖套件，所以看不到地圖。請在終端機執行："
                   "py -m pip install folium streamlit-folium")
    elif len(candidates) == 0:
        st.error("😢 沒有符合條件的餐廳，請先放寬側邊欄的條件。")
    else:
        # 10b-1 先排出推薦順序（跟推薦前五名分頁一樣的算法）
        ranked_map, _ = score_restaurants(candidates, budget, liked, acceptable)
        if personal_on:
            ranked_map = add_personal_bonus(ranked_map, my_ratings_all, my_favs_all)
        top5_names = list(ranked_map["店名"].head(5))

        # 10b-2 分成「有座標」和「沒座標」的店
        has_xy = ranked_map["緯度"].notna() & ranked_map["經度"].notna()
        on_map = ranked_map[has_xy]
        no_map = ranked_map[~has_xy]

        if len(on_map) == 0:
            st.warning("符合條件的餐廳都還沒有座標，沒辦法顯示在地圖上。")
        else:
            # 10b-3 建立地圖：中心點放在這些餐廳的平均位置
            center = [float(on_map["緯度"].mean()), float(on_map["經度"].mean())]
            fmap = folium.Map(location=center, zoom_start=17, tiles="OpenStreetMap")

            # 10b-4 一間一間放上標記
            for _, row in on_map.iterrows():
                popup_text = (
                    f"<b>{row['店名']}</b><br>"
                    f"{row['食物類型']}｜{row['價位']}｜Google {row['Google評分']}<br>"
                    f"步行 {int(row['步行分鐘'])} 分鐘｜推薦分數 {row['推薦分數']}<br>"
                    f"營業：{row['營業時間']}｜公休：{row['公休日']}"
                )
                if pd.notna(row["Google地圖連結"]):
                    popup_text += f"<br><a href='{row['Google地圖連結']}' target='_blank'>📍 開啟 Google 地圖</a>"
                popup = folium.Popup(popup_text, max_width=260)

                if row["店名"] in top5_names:
                    rank = top5_names.index(row["店名"]) + 1
                    folium.Marker(
                        location=[row["緯度"], row["經度"]],
                        tooltip=f"第 {rank} 名：{row['店名']}",
                        popup=popup,
                        icon=folium.Icon(color="red", icon="star"),
                    ).add_to(fmap)
                else:
                    folium.CircleMarker(
                        location=[row["緯度"], row["經度"]],
                        radius=7, color="white", weight=2,
                        fill=True, fill_color="#257de0", fill_opacity=0.9,
                        tooltip=row["店名"],
                        popup=popup,
                    ).add_to(fmap)

            # 10b-5 顯示地圖（returned_objects=[] 讓拖曳地圖時網頁不會一直重跑）
            try:
                st_folium(fmap, height=520, use_container_width=True, returned_objects=[])
            except Exception:
                st.warning("地圖載入失敗，但推薦清單、扭蛋機等其他功能都還可以用。")
            st.caption("🔴 推薦前五名　🔵 其他符合條件的餐廳")

        # 10b-6 誠實標示沒有座標的店
        if len(no_map) > 0:
            st.info(f"有 {len(no_map)} 間符合條件的餐廳還沒有座標，沒有顯示在地圖上："
                    + "、".join(no_map["店名"]))

    st.caption("※ 地圖底圖與座標來源：© OpenStreetMap contributors（ODbL 授權）")

# ===== 第十一段：美食扭蛋機分頁 =====
with tab_wheel:
    st.subheader("🎰 美食扭蛋機")
    st.write("選擇困難嗎？投一枚硬幣，讓扭蛋機幫你決定！會從**側邊欄條件**篩出來的餐廳裡扭一顆。")

    if not (GACHA_DIR / "idle.png").exists():
        st.error(f"找不到扭蛋機的圖片，請確認圖片放在：{GACHA_DIR}")
    elif len(candidates) == 0:
        st.error("😢 扭蛋機是空的！沒有符合條件的餐廳，請先放寬側邊欄的條件。")
    else:
        all_names = list(candidates["店名"])
        st.caption(f"機器裡有 {len(all_names)} 顆扭蛋（＝符合條件的餐廳）")

        # 11-1 版面切成左右兩邊：左邊扭蛋機、右邊顯示結果
        left, right = st.columns([1, 2], gap="large", vertical_alignment="center")

        with left:
            machine = st.empty()
            machine.image(str(GACHA_DIR / "idle.png"), width="stretch")
            clicked = st.button("🪙 投幣！", type="primary", width="stretch")
            if clicked:
                st.session_state["coins"] = st.session_state.get("coins", 0) + 1
            coins = st.session_state.get("coins", 0)
            if coins > 0:
                st.caption(f"你已經投了 {coins} 枚硬幣 🪙")

        if clicked:
            # 避免跟上一次扭到同一間（候選只有 1 間時例外）
            choices = all_names.copy()
            last = st.session_state.get("last_pick")
            if len(choices) > 1 and last in choices:
                choices.remove(last)
            pick = random.choice(choices)
            capsule = random.choice(CAPSULES)
            color = CAPSULE_COLORS[capsule]
            st.toast("叮！投幣成功 🪙")

            # 動畫播放時，右邊先顯示「轉動中」
            with right:
                waiting = st.empty()
                waiting.markdown("## 🎰 扭蛋機轉動中⋯⋯")

            # 11-2 扭蛋動畫：在同一個位置輪流換圖片
            # 第一幕：硬幣滑進投幣口
            for i in [1, 2, 3]:
                machine.image(str(GACHA_DIR / f"coin_{i}.png"), width="stretch")
                time.sleep(0.25)

            # 第二幕：轉把手，扭蛋在機器裡搖來搖去（約 3 秒）
            for i in range(22):
                frame = i % 4 + 1
                machine.image(str(GACHA_DIR / f"shake_{frame}.png"), width="stretch")
                time.sleep(0.15)

            # 第三幕：扭蛋掉出來
            machine.image(str(GACHA_DIR / f"out_{color}.png"), width="stretch")
            waiting.markdown(f"## {capsule} 掉出來了！")
            time.sleep(1.0)

            # 第四幕：扭蛋放大登場，左右搖一搖（製造懸念）
            machine.image(str(GACHA_DIR / f"big_{color}.png"), width="stretch")
            waiting.markdown("## 🤔 會是哪一間呢⋯⋯")
            time.sleep(0.6)
            for i in range(6):
                if i % 2 == 0:
                    machine.image(str(GACHA_DIR / f"bigL_{color}.png"), width="stretch")
                else:
                    machine.image(str(GACHA_DIR / f"bigR_{color}.png"), width="stretch")
                time.sleep(0.15)
            machine.image(str(GACHA_DIR / f"big_{color}.png"), width="stretch")
            time.sleep(0.5)

            # 第五幕：打開扭蛋！
            machine.image(str(GACHA_DIR / f"open_{color}.png"), width="stretch")
            time.sleep(1.2)

            # 動畫結束：機器回到原樣，清掉「轉動中」
            machine.image(str(GACHA_DIR / "idle.png"), width="stretch")
            waiting.empty()

            # 11-3 把結果記起來
            st.session_state["last_pick"] = pick
            st.session_state["last_capsule"] = capsule
            st.toast(f"🎉 扭到了：{pick}！")
            st.balloons()

        # 11-4 在右邊顯示扭到的餐廳（條件改了、店不在候選裡就不顯示）
        with right:
            pick = st.session_state.get("last_pick")
            if pick in all_names:
                capsule = st.session_state.get("last_capsule", "🟡")
                row = candidates[candidates["店名"] == pick].iloc[0]
                with st.container(border=True):
                    st.markdown(f"### {capsule} 扭到了⋯⋯")
                    st.markdown(f"## {row['店名']}！")
                    st.write(f"{row['食物類型']}｜步行 {int(row['步行分鐘'])} 分鐘｜"
                             f"價位 {row['價位']}｜Google 評分 {row['Google評分']}")
                    if pd.notna(row["營業時間"]):
                        st.caption(f"🕒 營業時間：{row['營業時間']}｜公休：{row['公休日']}")
                    if pd.notna(row["Google地圖連結"]):
                        st.link_button("📍 地圖", row["Google地圖連結"])
                st.caption("不滿意？再投一枚硬幣，不會連續扭到同一間喔。")
            else:
                st.info("👈 投一枚硬幣，看看今天吃什麼！")

# ===== 第十二段：下課吃什麼分頁 =====
with tab_break:
    st.subheader("⏰ 下課吃什麼")
    st.write("下課只有一點空檔？輸入你有幾分鐘，只推薦**來得及吃完再回來上課**的餐廳。")

    # 12-1 輸入空檔時間、選擇內用或外帶
    free_min = st.number_input("⏱️ 你有幾分鐘空檔？",
                               min_value=10, max_value=240, value=50, step=5)
    takeout_mode = st.toggle("🥡 外帶回教室吃（不算用餐時間，只推薦確定可外帶的店）",
                             disabled=not takeout_ready)

    # 12-2 算出每間店總共要花多少時間
    pool = candidates.copy()
    if takeout_mode:
        pool = pool[pool["外帶"] == "是"]
        meal = 0
    else:
        meal = MEAL_MIN
    pool["總共需要"] = pool["步行分鐘"] * 2 + WAIT_MIN + meal + BUFFER_MIN
    pool["剩下"] = free_min - pool["總共需要"]

    # 12-3 只留下來得及的店
    in_time = pool[pool["總共需要"] <= free_min]

    if len(pool) == 0:
        st.error("😢 沒有符合側邊欄條件的餐廳，請先放寬條件。")
    elif len(in_time) == 0:
        fastest = int(pool["總共需要"].min())
        st.error(f"😢 {free_min} 分鐘來不及吃完，最快的一間也要 {fastest} 分鐘。")
        st.info("💡 可以試試看：改成外帶，或在側邊欄把步行時間放寬。")
    else:
        ranked_break, used_break = score_restaurants(in_time, budget, liked, acceptable)
        if personal_on:
            ranked_break = add_personal_bonus(ranked_break, my_ratings_all, my_favs_all)
        top_break = ranked_break.head(5)
        st.success(f"有 **{len(in_time)}** 間來得及！以下是推薦分數最高的 {len(top_break)} 間")

        # 12-4 每間店顯示時間怎麼算的
        rank = 1
        for _, row in top_break.iterrows():
            walk = int(row["步行分鐘"])
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    st.markdown(f"#### {rank}. {row['店名']}")
                    detail = f"🚶 去 {walk} ＋ ⏳ 候餐 {WAIT_MIN}"
                    if meal > 0:
                        detail += f" ＋ 🍽️ 用餐 {meal}"
                    detail += f" ＋ 🚶 回 {walk} ＋ 🛟 緩衝 {BUFFER_MIN}"
                    detail += f" ＝ **{int(row['總共需要'])} 分鐘**"
                    st.write(detail)
                    st.caption(f"{row['食物類型']}｜價位 {row['價位']}｜Google 評分 {row['Google評分']}"
                               f"｜推薦分數 {row['推薦分數']}")
                    if personal_on and row["個人化說明"] != "":
                        st.caption("💖 " + row["個人化說明"])
                with right:
                    st.metric("還剩", f"{int(row['剩下'])} 分")
                    if pd.notna(row["Google地圖連結"]):
                        st.link_button("📍 地圖", row["Google地圖連結"])
            rank = rank + 1

        with st.expander(f"看全部 {len(in_time)} 間來得及的餐廳"):
            st.dataframe(ranked_break[["店名", "步行分鐘", "總共需要", "剩下", "推薦分數"]],
                         hide_index=True, width="stretch")

    st.caption(f"※ 時間估計：步行來回（從政大校門算）＋ 候餐 {WAIT_MIN} 分 ＋ 用餐 {MEAL_MIN} 分"
               f" ＋ 緩衝 {BUFFER_MIN} 分。候餐和用餐是固定估計值，不是即時排隊資訊。")
    st.caption("※ 也會套用側邊欄的預算、料理、步行、素食條件；"
               "如果勾了「只看有營業的店」，也會確認吃完之前店不會關。")

# ===== 第十三段：多人聚餐分頁 =====
with tab_group:
    st.subheader("👥 多人聚餐")
    st.write("大家意見不一樣嗎？每個人輸入自己的條件，找出**全體都能接受**的餐廳。")
    st.caption("這個分頁有自己的條件，不使用左邊側邊欄的設定。")

    # 13-1 輸入人數和每位成員的條件
    top_left, top_right = st.columns(2)
    with top_left:
        people = st.number_input("👥 幾個人一起吃？", min_value=2, max_value=6, value=3)
    with top_right:
        group_walk = st.slider("🚶 大家最多願意走幾分鐘", min_value=1, max_value=20,
                               value=10, key="group_walk")

    members = []
    for i in range(people):
        with st.container(border=True):
            c1, c2, c3, c4, c5 = st.columns([1.2, 1, 2, 2, 1])
            name = c1.text_input("名字", value=f"成員{i + 1}", key=f"m{i}_name")
            m_budget = c2.number_input("預算（元）", min_value=1, max_value=2000,
                                       value=200, step=10, key=f"m{i}_budget")
            m_liked = c3.multiselect("😍 喜歡", all_cuisines, key=f"m{i}_liked")
            m_ok = c4.multiselect("🙂 可接受", all_cuisines, key=f"m{i}_ok")
            m_veg = c5.checkbox("🥬 吃素", key=f"m{i}_veg", disabled=not veg_ready)

        # 名字空白或重複的話，自動改成不重複的名字
        name = name.strip() or f"成員{i + 1}"
        used_names = [m["name"] for m in members]
        if name in used_names:
            name = f"{name}({i + 1})"

        members.append({"name": name, "budget": m_budget,
                        "liked": m_liked, "ok": m_ok, "veg": m_veg})

    # 13-2 硬性條件：用「最低預算」當上限、有人吃素就只留確定有素食的店
    min_budget = min(m["budget"] for m in members)
    anyone_veg = any(m["veg"] for m in members)

    group_conditions = {}
    group_conditions[f"價格上限 ≤ 最低預算 {min_budget} 元"] = df["價格上限"] <= min_budget
    group_conditions[f"步行 ≤ {group_walk} 分鐘"] = df["步行分鐘"] <= group_walk
    if anyone_veg:
        group_conditions["有素食（有人吃素）"] = df["素食"] == "是"

    keep = pd.Series(True, index=df.index)
    for mask in group_conditions.values():
        keep = keep & mask
    group_pool = df[keep].copy()

    st.info(f"💰 預算上限取大家的**最低預算：{min_budget} 元**，避免有人超出預算。")

    if len(group_pool) == 0:
        st.error("😢 沒有餐廳能同時滿足所有人")
        st.write("每個條件「單獨」來看，各有幾間符合：")
        for cond_name, mask in group_conditions.items():
            st.write(f"- {cond_name}：{mask.sum()} 間")
        st.info("💡 可以試試看：把步行時間調長一點，或請預算最低的人稍微提高預算。")
    else:
        # 13-3 幫每位成員分別算出個人分數 S
        names = []
        for m in members:
            scored, _ = score_restaurants(group_pool, m["budget"], m["liked"], m["ok"])
            group_pool[m["name"]] = scored["推薦分數"]
            names.append(m["name"])

        # 13-4 群體分數 G = 0.7 × 平均 + 0.3 × 最低
        group_pool["平均"] = group_pool[names].mean(axis=1)
        group_pool["最低"] = group_pool[names].min(axis=1)
        group_pool["群體分數"] = (0.7 * group_pool["平均"] + 0.3 * group_pool["最低"]).round(1)
        group_pool = group_pool.sort_values(["群體分數", "最低"], ascending=[False, False])

        top_group = group_pool.head(5)
        st.success(f"有 **{len(group_pool)}** 間大家都能接受，以下是群體分數最高的 {len(top_group)} 間")

        # 13-5 卡片：顯示每個人的分數
        rank = 1
        for _, row in top_group.iterrows():
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    st.markdown(f"#### {rank}. {row['店名']}")
                    st.caption(f"{row['食物類型']}｜步行 {int(row['步行分鐘'])} 分鐘｜"
                               f"價位 {row['價位']}｜Google 評分 {row['Google評分']}")
                    score_text = "｜".join(f"{n} {row[n]}" for n in names)
                    st.write("🙋 每個人的分數：" + score_text)
                    unhappy = min(names, key=lambda n: row[n])
                    st.caption(f"最不滿意的是 {unhappy}（{row[unhappy]} 分）")
                with right:
                    st.metric("群體分數", row["群體分數"])
                    if pd.notna(row["Google地圖連結"]):
                        st.link_button("📍 地圖", row["Google地圖連結"])
            rank = rank + 1

        with st.expander("📊 看全部排名和每個人的分數"):
            st.dataframe(group_pool[["店名", "群體分數"] + names],
                         hide_index=True, width="stretch")

    st.caption("※ 群體分數 G = 0.7 × 大家個人分數的平均 ＋ 0.3 × 最低的個人分數。"
               "加入最低分，是為了避免只照顧到多數人、犧牲少數人。")

# ===== 第十四段：收藏評分分頁 =====
with tab_favorite:
    st.subheader("⭐ 收藏與評分")

    if not db_ok:
        st.error("資料庫開啟失敗，所以這次不能收藏和評分。請重新執行網站試試看。")
    elif user == "":
        st.info("👈 請先在側邊欄最下面輸入一個**匿名代號**，才能收藏和評分。")
    else:
        st.write(f"嗨，**{user}**！你的收藏和評分會存在這台電腦的資料庫裡，關掉網站也不會不見。")

        # 上一次按按鈕留下的訊息（顯示一次就刪掉）
        if "flash" in st.session_state:
            st.success("✅ " + st.session_state.pop("flash"))

        # 14-1 選一間店：收藏或評分
        with st.container(border=True):
            st.markdown("#### ✍️ 收藏或評分一間餐廳")
            shop = st.selectbox("選擇餐廳", list(df["店名"]), key="fav_shop")
            my_ratings = get_ratings(user)
            my_favs = get_favorites(user)

            stars = st.radio("給幾顆星？", [1, 2, 3, 4, 5],
                             index=my_ratings.get(shop, 3) - 1, horizontal=True,
                             format_func=lambda n: "⭐" * n, key=f"stars_{shop}")

            b1, b2 = st.columns(2)
            if b1.button("💾 儲存評分", width="stretch"):
                set_rating(user, shop, stars)
                st.session_state["flash"] = f"已幫「{shop}」評 {stars} 顆星"
                st.rerun()
            if shop in my_favs:
                if b2.button("💔 取消收藏", width="stretch"):
                    remove_favorite(user, shop)
                    st.session_state["flash"] = f"已取消收藏「{shop}」"
                    st.rerun()
            else:
                if b2.button("❤️ 加入收藏", width="stretch"):
                    add_favorite(user, shop)
                    st.session_state["flash"] = f"已收藏「{shop}」"
                    st.rerun()

            status = []
            if shop in my_ratings:
                status.append(f"你評過 {'⭐' * my_ratings[shop]}")
            if shop in my_favs:
                status.append("❤️ 已收藏")
            if len(status) == 0:
                status.append("還沒評分、也還沒收藏")
            st.caption("目前狀態：" + "｜".join(status))

        # 14-2 我的收藏清單
        st.markdown(f"#### ❤️ 我的收藏（{len(my_favs)} 間）")
        if len(my_favs) == 0:
            st.caption("還沒有收藏的餐廳。")
        for name in my_favs:
            info = df[df["店名"] == name]
            with st.container(border=True):
                left, right = st.columns([4, 1])
                with left:
                    star_text = "⭐" * my_ratings[name] if name in my_ratings else "未評分"
                    st.markdown(f"**{name}**　{star_text}")
                    if len(info) > 0:
                        r = info.iloc[0]
                        st.caption(f"{r['食物類型']}｜步行 {int(r['步行分鐘'])} 分鐘｜"
                                   f"價位 {r['價位']}｜Google 評分 {r['Google評分']}")
                    else:
                        st.caption("（目前的資料裡已經沒有這間店）")
                with right:
                    if st.button("移除", key=f"remove_{name}", width="stretch"):
                        remove_favorite(user, name)
                        st.rerun()

        # 14-3 我的評分紀錄
        st.markdown(f"#### ⭐ 我的評分紀錄（{len(my_ratings)} 間）")
        if len(my_ratings) == 0:
            st.caption("還沒有評分紀錄。")
        else:
            rating_table = pd.DataFrame({
                "店名": list(my_ratings.keys()),
                "我的評分": ["⭐" * n for n in my_ratings.values()],
            })
            st.dataframe(rating_table, hide_index=True, width="stretch")

        # 14-4 清除我的紀錄（規劃書：提供清除紀錄功能）
        with st.expander("🗑️ 清除我的紀錄"):
            st.write(f"會刪除代號「{user}」的**所有收藏和評分**，刪除後無法復原。")
            sure = st.checkbox("我確定要刪除", key="clear_sure")
            if st.button("刪除我的所有紀錄", disabled=not sure, type="primary"):
                clear_user(user)
                st.session_state["flash"] = "已清除你的所有紀錄"
                st.rerun()

    st.caption("※ 只用匿名代號儲存，不需要真實姓名、學號或定位。")

# ===== 第十五段：統計圖表分頁 =====
def style_bar_chart(fig, title):
    # 15-0 統一所有長條圖的樣式：同一個顏色、圓角、留白、淡淡的格線
    fig.update_traces(marker_color=BAR_COLOR, marker_cornerradius=4)
    fig.update_layout(title=title, bargap=0.35, showlegend=False,
                      margin=dict(l=10, r=10, t=50, b=10), height=360)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(showgrid=True, gridcolor="rgba(128,128,128,0.15)")
    return fig


with tab_stats:
    st.subheader("📊 統計圖表")

    # 15-1 最上面放幾個重點數字
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("餐廳數", f"{len(df)} 間")
    k2.metric("平均 Google 評分", f"{df['Google評分'].mean():.2f}")
    k3.metric("平均步行時間", f"{df['步行分鐘'].mean():.1f} 分鐘")
    dates = pd.to_datetime(df["更新日期"], errors="coerce")
    if dates.notna().any():
        k4.metric("資料更新日期", dates.max().strftime("%Y-%m-%d"))
    else:
        k4.metric("資料更新日期", "未知")

    if px is None:
        st.warning("還沒安裝 Plotly，所以看不到圖表。請在終端機執行：py -m pip install plotly")
    else:
        # 15-2 料理類型：每種有幾間
        type_count = df["食物類型"].value_counts().reset_index()
        type_count.columns = ["食物類型", "餐廳數"]
        type_count = type_count.sort_values("餐廳數")
        fig1 = px.bar(type_count, x="餐廳數", y="食物類型", orientation="h")
        fig1 = style_bar_chart(fig1, "🍜 各類料理有幾間")
        fig1.update_xaxes(showgrid=True, gridcolor="rgba(128,128,128,0.15)")
        fig1.update_yaxes(showgrid=False, title=None)

        # 15-3 價位：每個區間有幾間（照便宜到貴排）
        price_order = list(PRICE_MAX.keys())
        price_count = df["價位"].value_counts().reindex(price_order, fill_value=0).reset_index()
        price_count.columns = ["價位", "餐廳數"]
        fig2 = px.bar(price_count, x="價位", y="餐廳數")
        fig2 = style_bar_chart(fig2, "💰 各價位有幾間")

        # 15-4 各類料理的平均 Google 評分
        type_rating = df.groupby("食物類型")["Google評分"].mean().round(2).reset_index()
        type_rating.columns = ["食物類型", "平均評分"]
        type_rating = type_rating.sort_values("平均評分")
        fig3 = px.bar(type_rating, x="平均評分", y="食物類型", orientation="h",
                      range_x=[0, 5])
        fig3 = style_bar_chart(fig3, "⭐ 各類料理的平均 Google 評分")
        fig3.update_xaxes(showgrid=True, gridcolor="rgba(128,128,128,0.15)")
        fig3.update_yaxes(showgrid=False, title=None)

        # 15-5 步行時間：走幾分鐘的店有幾間
        walk_count = df["步行分鐘"].value_counts().sort_index().reset_index()
        walk_count.columns = ["步行分鐘", "餐廳數"]
        fig4 = px.bar(walk_count, x="步行分鐘", y="餐廳數")
        fig4 = style_bar_chart(fig4, "🚶 從校門走幾分鐘")
        fig4.update_xaxes(dtick=1, title="步行分鐘")

        # 15-6 兩張一排排好
        row1_left, row1_right = st.columns(2)
        row1_left.plotly_chart(fig1, width="stretch")
        row1_right.plotly_chart(fig2, width="stretch")
        row2_left, row2_right = st.columns(2)
        row2_left.plotly_chart(fig3, width="stretch")
        row2_right.plotly_chart(fig4, width="stretch")

        # 15-7 圖表背後的數字（給想看表格的人）
        with st.expander("📋 看圖表背後的數字"):
            t1, t2 = st.columns(2)
            t1.dataframe(type_count.sort_values("餐廳數", ascending=False),
                         hide_index=True, width="stretch")
            t2.dataframe(type_rating.sort_values("平均評分", ascending=False),
                         hide_index=True, width="stretch")

    st.caption(f"※ 評分來源：Google 評分；共 {len(df)} 間餐廳。滑鼠移到長條上可以看詳細數字。")

# ===== 第十六段：全部餐廳分頁 =====
with tab_all:
    st.subheader("📋 全部餐廳")
    st.write(f"目前資料庫共有 **{len(df)}** 間餐廳")

    # 如果有價位寫錯的店，跳出黃色提醒
    bad_price = df[df["價格上限"].isna()]
    if len(bad_price) > 0:
        st.warning(f"有 {len(bad_price)} 間餐廳的價位格式看不懂："
                   + "、".join(bad_price["店名"]))

    # 16-1 表格多顯示營業、素食、外帶；沒有資料的格子顯示 NO_DATA_TEXT
    all_cols = SHOW_COLUMNS + ["營業時間", "公休日", "素食", "外帶"]
    table = df[all_cols].copy()
    for col in ["營業時間", "公休日", "素食", "外帶"]:
        table[col] = table[col].fillna(NO_DATA_TEXT)
    st.dataframe(table, hide_index=True, width="stretch")
    st.caption(f"※ 評分來源：Google 評分；步行時間從政大校門起算；「{NO_DATA_TEXT}」表示目前沒有這項資料")

    # 16-2 顯示資料最後更新日；太久沒更新就提醒（規劃書：資料過期要標示）
    dates = pd.to_datetime(df["更新日期"], errors="coerce")
    if dates.notna().any():
        last_update = dates.max()
        days_old = (taipei_now() - last_update).days
        st.caption(f"📅 資料最後更新：{last_update.strftime('%Y-%m-%d')}（{days_old} 天前）")
        if days_old > 180:
            st.warning("資料已經超過半年沒有更新，價格和營業時間可能有變動，建議重新查核。")
    else:
        st.caption("📅 資料更新日期：未知")

    with st.expander("📋 資料完整度"):
        for col in OPTIONAL_COLUMNS:
            filled = df[col].notna().sum()
            st.write(f"- {col}：{filled} / {len(df)} 間已填")