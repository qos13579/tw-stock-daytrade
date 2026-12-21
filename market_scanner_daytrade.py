import time
import io
import wave
import struct
import math
import base64
import datetime
import pytz
import requests
import urllib3
import pandas as pd
import streamlit as st
from fugle_marketdata import RestClient

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
TW_TZ = pytz.timezone('Asia/Taipei')

st.set_page_config(page_title="台股當沖全市場監控與損益結算看板", layout="wide")
st.title("🚀 台股全市場海選 + 外資籌碼選股 + 死盯買賣損益看板")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}

@st.cache_data
def generate_wav_sound(mode="buy"):
    sample_rate = 44100
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        freqs = [(880, 0.22), (1174.66, 0.40)] if mode == "buy" else [(523.25, 0.22), (392.00, 0.40)]
        for freq, dur in freqs:
            for i in range(int(sample_rate * dur)):
                t = i / sample_rate
                env = math.exp(-t * 7)
                val = int(32767 * 0.6 * env * math.sin(2 * math.pi * freq * t))
                wf.writeframes(struct.pack('<h', val))
    return base64.b64encode(buf.getvalue()).decode()

def play_alert_sound(mode="buy"):
    b64_wav = generate_wav_sound(mode)
    st.markdown(f'<audio autoplay="true"><source src="data:audio/wav;base64,{b64_wav}" type="audio/wav"></audio>', unsafe_allow_html=True)

@st.cache_data(ttl=3600)
def scan_premarket_chips(min_f_lots=500, vol_mult=1.3):
    twse_base = "https://www." + "twse.com.tw/rwd/zh/fund/T86"
    tpex_base = "https://www." + "tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php"
    
    valid_days = []
    curr = datetime.datetime.now(TW_TZ).date()
    for _ in range(10):
        if curr.weekday() < 5:
            d_str = curr.strftime("%Y%m%d")
            try:
                res = requests.get(f"{twse_base}?date={d_str}&selectType=ALLBUT0999&response=json", headers=HEADERS, verify=False, timeout=6).json()
                if res.get("stat") == "OK" and len(res.get("data", [])) > 100:
                    df = pd.DataFrame(res["data"], columns=res["fields"])
                    df = df[["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)"]].copy()
                    df.columns = ["代號", "名稱", f"外資_{d_str}"]
                    df["代號"] = df["代號"].str.strip()
                    df = df[df["代號"].str.len() == 4]
                    df[f"外資_{d_str}"] = df[f"外資_{d_str}"].str.replace(",", "").astype(float) // 1000
                    valid_days.append((d_str, df))
            except Exception:
                pass
        if len(valid_days) == 2:
            break
        curr -= datetime.timedelta(days=1)

    chip_list = []
    if len(valid_days) == 2:
        d0, df0 = valid_days[0]
        d1, df1 = valid_days[1]
        m_twse = pd.merge(df0, df1[["代號", f"外資_{d1}"]], on="代號", how="inner")
        m_twse = m_twse[(m_twse[f"外資_{d0}"] >= min_f_lots) & (m_twse[f"外資_{d1}"] > 0)]
        for _, r in m_twse.iterrows():
            chip_list.append({"代號": r["代號"], "名稱": r["名稱"], "市場": "上市", "最新外資(張)": int(r[f"外資_{d0}"]), "前日外資(張)": int(r[f"外資_{d1}"])})

    otc_days = []
    curr_otc = datetime.datetime.now(TW_TZ).date()
    for _ in range(10):
        if curr_otc.weekday() < 5:
            roc_d = f"{curr_otc.year - 1911}/{curr_otc.strftime('%m/%d')}"
            try:
                res_o = requests.get(f"{tpex_base}?l=zh-tw&o=json&se=EW&t=D&d={roc_d}", headers=HEADERS, verify=False, timeout=6).json()
                rows_o = res_o.get("aaData", [])
                if len(rows_o) > 100:
                    parsed = []
                    for row in rows_o:
                        code = str(row[0]).strip()
                        if len(code) == 4 and code.isdigit():
                            f_net = float(str(row[10]).replace(",", "")) // 1000
                            parsed.append({"代號": code, "名稱": str(row[1]).strip(), "f_net": f_net})
                    otc_days.append((roc_d, pd.DataFrame(parsed)))
            except Exception:
                pass
        if len(otc_days) == 2:
            break
        curr_otc -= datetime.timedelta(days=1)

    if len(otc_days) == 2:
        _, odf0 = otc_days[0]
        _, odf1 = otc_days[1]
        m_otc = pd.merge(odf0, odf1[["代號", "f_net"]], on="代號", suffixes=("_0", "_1"))
        m_otc = m_otc[(m_otc["f_net_0"] >= min_f_lots) & (m_otc["f_net_1"] > 0)]
        for _, r in m_otc.iterrows():
            chip_list.append({"代號": r["代號"], "名稱": r["名稱"], "市場": "上櫃", "最新外資(張)": int(r["f_net_0"]), "前日外資(張)": int(r["f_net_1"])})

    if not chip_list:
        return pd.DataFrame()

    df_chips = pd.DataFrame(chip_list).drop_duplicates(subset=["代號"])

    vol_ratios = []
    yh_chart_base = "https://query1.finance." + "https://yahoo.com"
    for code in df_chips["代號"]:
        try:
            suffix = ".TW" if df_chips.loc[df_chips["代號"] == code, "市場"].values[0] == "上市" else ".TWO"
            c_res = requests.get(f"{yh_chart_base}{code}{suffix}?range=10d&interval=1d", headers=HEADERS, timeout=4).json()
            vols = c_res["chart"]["result"][0]["indicators"]["quote"][0]["volume"]
            vols = [v for v in vols if v is not None and v > 0]
            if len(vols) >= 3:
                avg_prev = sum(vols[:-1][-5:]) / len(vols[:-1][-5:])
                ratio = round(vols[-1] / avg_prev, 2) if avg_prev > 0 else 1.0
            else:
                ratio = 1.0
        except Exception:
            ratio = 1.0
        vol_ratios.append(ratio)

    df_chips["量增倍數"] = vol_ratios
    df_chips = df_chips[df_chips["量增倍數"] >= vol_mult].sort_values(by=["最新外資(張)", "量增倍數"], ascending=[False, False]).head(10)
    return df_chips
default_key = ""
try:
    default_key = st.secrets.get("FUGLE_API_KEY", "")
except Exception:
    pass

if "premarket_codes" not in st.session_state:
    st.session_state.premarket_codes = ""
if "df_chips_result" not in st.session_state:
    st.session_state.df_chips_result = pd.DataFrame()

with st.sidebar:
    st.header("篩選與監控參數")
    if default_key:
        st.success("✅ 已自動載入雲端 Fugle API Key")
        api_key = default_key
    else:
        api_key = st.text_input("請輸入 Fugle API Key", type="password")
        
    enable_sound = st.checkbox("🔔 開啟買賣訊號音效提醒", value=True)
    col_b1, col_b2 = st.columns(2)
    with col_b1:
        if st.button("🔊 買進音"):
            play_alert_sound("buy")
    with col_b2:
        if st.button("🔉 賣出音"):
            play_alert_sound("sell")
            
    st.divider()
    st.subheader("🏦 盤前外資籌碼 + 量增選股")
    chip_min_foreign = st.number_input("外資連買：最新單日買超門檻 (張)", value=500, step=100)
    chip_vol_mult = st.number_input("成交量放大倍數 (對比5日均量)", value=1.3, step=0.1)
    if st.button("🔍 一鍵篩選上市櫃外資連買股"):
        with st.spinner("正在掃描上市櫃外資近兩日買超與量增倍數..."):
            df_c_res = scan_premarket_chips(chip_min_foreign, chip_vol_mult)
            st.session_state.df_chips_result = df_c_res
            if not df_c_res.empty:
                st.session_state.premarket_codes = ", ".join(df_c_res["代號"].tolist()[:5])
                st.success(f"已篩出 {len(df_c_res)} 檔，並自動帶入前 5 檔至下方預備名單！")
            else:
                st.warning("目前無符合外資連買與量增倍數之標的，可調低門檻再試。")

    custom_watchlist = st.text_input(
        "📌 盤前自選預備名單 (代號用逗號隔開)",
        value=st.session_state.premarket_codes
    )
    st.session_state.premarket_codes = custom_watchlist

    st.divider()
    min_change_pct = st.number_input("全市場海選：最低漲幅 (%)", value=1.5, step=0.5)
    max_change_pct = st.number_input("全市場海選：最高漲幅 (% 排除漲停)", value=9.5, step=0.5)
    min_total_vol = st.number_input("全市場海選：最低總成交量 (張)", value=2000, step=500)
    top_n = st.slider("自動鎖定前幾名強勢股", min_value=1, max_value=4, value=3)
    st.divider()
    vol_threshold = st.number_input("買進觸發：單筆或區間爆量門檻 (張)", min_value=1, value=10)
    sell_mode = st.selectbox("賣出觸發條件", options=["KD向下 或 跌破均價線", "僅看 KD 轉弱向下", "KD向下 且 跌破均價線"], index=0)
    stop_loss_pct = st.number_input("強制停損門檻：跌破買進價 (%)", min_value=0.5, max_value=10.0, value=1.5, step=0.5)
    k_timeframe = st.selectbox("KD 計算週期 (分K)", options=["1", "5", "15"], index=1)
    refresh_sec = st.slider("畫面更新頻率 (秒)", min_value=5, max_value=15, value=6)
    
    st.divider()
    if st.button("🗑️ 清空持倉與結算紀錄"):
        st.session_state.active_positions = {}
        st.session_state.trade_history = []
        st.rerun()

def fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol):
    candidates = []
    yh_prefix = "https://tw.stock." + "https://yahoo.com" + "_td-stock/api/resource/"
    urls = [
        yh_prefix + "StockServices.rank;exchange=TAI;listType=up;period=1d",
        yh_prefix + "StockServices.rank;exchange=TWO;listType=up;period=1d"
    ]
    for url in urls:
        try:
            res = requests.get(url, headers=HEADERS, timeout=6).json()
            items = res.get("list", [])
            for item in items:
                code = item.get("symbol", "").split(".")[0]
                if len(code) != 4 or not code.isdigit():
                    continue
                price = float(item.get("price", {}).get("raw", 0))
                pct_str = str(item.get("changePercent", {}).get("raw", "0")).replace("%", "").replace("+", "")
                pct = float(pct_str) if pct_str else 0
                vol_lots = int(item.get("volume", {}).get("raw", 0)) // 1000
                if min_pct <= pct <= max_pct and vol_lots >= min_vol and price > 0:
                    candidates.append({
                        "代號": code, "名稱": item.get("symbolName", code),
                        "現價": price, "漲幅(%)": round(pct, 2), "總量(張)": vol_lots
                    })
        except Exception:
            continue
    return candidates

def scan_full_market(min_pct, max_pct, min_vol, limit=3):
    # 優先使用盤中即時更新的 Yahoo 股市上市櫃即時強勢排行
    candidates = fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol)
    if candidates:
        df = pd.DataFrame(candidates).drop_duplicates(subset=["代號"])
        df = df.sort_values(by=["總量(張)", "漲幅(%)"], ascending=[False, False]).head(limit)
        return df, "Yahoo股市盤中即時排行", len(candidates)

    # 若盤前 (09:00前) 排行尚未產生，才退回抓官方昨日收盤快照當參考
    source_name = "證交所/櫃買昨日收盤參考"
    twse_url = "https://openapi." + "twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    tpex_url = "https://www." + "tpex.org.tw/openapi/v1/tpex_mainboard_quotes"
    raw_count = 0
    try:
        res = requests.get(twse_url, headers=HEADERS, verify=False, timeout=5).json()
        raw_count += len(res)
        for item in res:
            code = item.get("Code", "")
            if len(code) != 4 or not code.isdigit():
                continue
            try:
                close_p = float(item.get("ClosingPrice", 0))
                change_p = float(item.get("Change", 0))
                vol_lots = int(item.get("TradeVolume", 0)) // 1000
                prev_p = close_p - change_p
                pct = (change_p / prev_p * 100) if prev_p > 0 else 0
                if min_pct <= pct <= max_pct and vol_lots >= min_vol and close_p > 0:
                    candidates.append({
                        "代號": code, "名稱": item.get("Name", ""),
                        "現價": close_p, "漲幅(%)": round(pct, 2), "總量(張)": vol_lots
                    })
            except Exception:
                continue
    except Exception:
        pass

    if not candidates:
        return pd.DataFrame(), source_name, raw_count

    df = pd.DataFrame(candidates).drop_duplicates(subset=["代號"])
    df = df.sort_values(by=["總量(張)", "漲幅(%)"], ascending=[False, False]).head(limit)
    return df, source_name, raw_count
    
    try:
        res = requests.get(twse_url, headers=HEADERS, verify=False, timeout=5).json()
        raw_count += len(res)
        for item in res:
            code = item.get("Code", "")
            if len(code) != 4 or not code.isdigit():
                continue
            try:
                close_p = float(item.get("ClosingPrice", 0))
                change_p = float(item.get("Change", 0))
                vol_lots = int(item.get("TradeVolume", 0)) // 1000
                prev_p = close_p - change_p
                pct = (change_p / prev_p * 100) if prev_p > 0 else 0
                if min_pct <= pct <= max_pct and vol_lots >= min_vol and close_p > 0:
                    candidates.append({
                        "代號": code, "名稱": item.get("Name", ""),
                        "現價": close_p, "漲幅(%)": round(pct, 2), "總量(張)": vol_lots
                    })
            except Exception:
                continue
    except Exception:
        pass

    try:
        res_otc = requests.get(tpex_url, headers=HEADERS, verify=False, timeout=5).json()
        raw_count += len(res_otc)
        for item in res_otc:
            code = item.get("SecuritiesCompanyCode", "")
            if len(code) != 4 or not code.isdigit():
                continue
            try:
                close_p = float(item.get("Close", 0))
                change_p = float(item.get("Change", 0))
                vol_lots = int(item.get("TradingShares", 0)) // 1000
                prev_p = close_p - change_p
                pct = (change_p / prev_p * 100) if prev_p > 0 else 0
                if min_pct <= pct <= max_pct and vol_lots >= min_vol and close_p > 0:
                    candidates.append({
                        "代號": code, "名稱": item.get("CompanyName", ""),
                        "現價": close_p, "漲幅(%)": round(pct, 2), "總量(張)": vol_lots
                    })
            except Exception:
                continue
    except Exception:
        pass

    if not candidates and raw_count == 0:
        candidates = fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol)
        if candidates:
            source_name = "Yahoo股市海外備援源"
            raw_count = len(candidates)

    if not candidates:
        return pd.DataFrame(), source_name, raw_count
    
    df = pd.DataFrame(candidates).drop_duplicates(subset=["代號"])
    df = df.sort_values(by=["總量(張)", "漲幅(%)"], ascending=[False, False]).head(limit)
    return df, source_name, raw_count

def calc_kd(df, n=9):
    low_min = df['low'].rolling(window=n, min_periods=1).min()
    high_max = df['high'].rolling(window=n, min_periods=1).max()
    rsv = (df['close'] - low_min) / (high_max - low_min + 1e-9) * 100
    k_list, d_list = [], []
    k_prev, d_prev = 50.0, 50.0
    for r in rsv:
        k_curr = (2/3) * k_prev + (1/3) * r
        d_curr = (2/3) * d_prev + (1/3) * k_curr
        k_list.append(round(k_curr, 2))
        d_list.append(round(d_curr, 2))
        k_prev, d_prev = k_curr, d_curr
    df['K'] = k_list
    df['D'] = d_list
    return df
if not api_key:
    st.warning("👈 請在左側輸入 Fugle API Key，或在 Streamlit Cloud Secrets 設定 FUGLE_API_KEY。")
    st.stop()

client = RestClient(api_key=api_key)

if "active_positions" not in st.session_state:
    st.session_state.active_positions = {}
if "trade_history" not in st.session_state:
    st.session_state.trade_history = []
if "last_scan_time" not in st.session_state:
    st.session_state.last_scan_time = 0
if "df_top" not in st.session_state:
    st.session_state.df_top = pd.DataFrame()
if "data_source" not in st.session_state:
    st.session_state.data_source = ""
if "raw_count" not in st.session_state:
    st.session_state.raw_count = 0
if "prev_vols" not in st.session_state:
    st.session_state.prev_vols = {}

now_ts = time.time()
now_tw = datetime.datetime.now(TW_TZ)
now_str = now_tw.strftime("%H:%M:%S")
date_str = now_tw.strftime("%Y-%m-%d")

if now_ts - st.session_state.last_scan_time > 30 or st.session_state.df_top.empty:
    st.session_state.df_top, st.session_state.data_source, st.session_state.raw_count = scan_full_market(
        min_change_pct, max_change_pct, min_total_vol, limit=top_n
    )
    st.session_state.last_scan_time = now_ts

df_top = st.session_state.df_top
sound_to_play = None

st.caption(f"🟢 系統連線正常 | 台灣時間：{now_str} | 海選來源：{st.session_state.data_source} (已掃描 {st.session_state.raw_count} 檔)")

if not st.session_state.df_chips_result.empty:
    with st.expander("🏦 查看本次篩選出的「上市櫃外資連買 + 量增」籌碼名單", expanded=True):
        st.dataframe(st.session_state.df_chips_result, use_container_width=True, hide_index=True)

watch_dict = {}
if custom_watchlist.strip():
    for raw_c in custom_watchlist.split(","):
        c_clean = raw_c.strip()
        if len(c_clean) == 4 and c_clean.isdigit():
            watch_dict[c_clean] = "外資/自選股"

if not df_top.empty:
    for _, row in df_top.iterrows():
        if row["代號"] not in watch_dict:
            watch_dict[row["代號"]] = row["名稱"]

for pos_sym, pos_info in st.session_state.active_positions.items():
    if pos_sym not in watch_dict:
        watch_dict[pos_sym] = pos_info["名稱"]

st.subheader("🔒 觸發買進後「死盯追蹤中」持倉（直到出現賣出或停損訊號才解除）")
if not st.session_state.active_positions:
    st.info("目前無持有追蹤中的標的（一旦某檔股票觸發買進訊號，就會自動鎖定在此處死盯賣出點）")
else:
    pos_cols = st.columns(len(st.session_state.active_positions))
    for i, (p_sym, p_data) in enumerate(list(st.session_state.active_positions.items())):
        with pos_cols[i]:
            curr_p = p_data.get("最新價", p_data["買進價"])
            diff = round(curr_p - p_data["買進價"], 2)
            diff_pct = round((diff / p_data["買進價"]) * 100, 2) if p_data["買進價"] > 0 else 0
            st.error(f"🔥 死盯中：{p_data['名稱']} ({p_sym})")
            st.metric("目前現價 vs 買進價", f"{curr_p} (買:{p_data['買進價']})", f"{diff:+} ({diff_pct:+}%)")
            st.caption(f"買進時間：{p_data['買進時間']} | 買進原因：{p_data['買進原因']}")

st.divider()

st.subheader("📊 全市場自動海選：今日強勢活躍標的")
if df_top.empty:
    st.info("目前尚無符合條件標的，請稍候或調低左側篩選門檻。")
else:
    st.dataframe(df_top, use_container_width=True, hide_index=True)

st.subheader("🎯 即時監控引擎（含外資籌碼股、海選強勢股與死盯持倉）")
if watch_dict:
    cols = st.columns(min(len(watch_dict), 4))
    for idx, (sym, name) in enumerate(watch_dict.items()):
        col_box = cols[idx % 4]
        try:
            quote = client.stock.intraday.quote(symbol=sym)
            candles = client.stock.intraday.candles(symbol=sym, timeframe=k_timeframe)
            
            real_name = quote.get('name', name)
            df_c = pd.DataFrame(candles['data'])
            df_c = calc_kd(df_c)
            
            last_p = quote.get('lastPrice', 0)
            last_sz = quote.get('lastSize', 0)
            total_vol = quote.get('total', {}).get('tradeVolume', 0)
            avg_p = quote.get('avgPrice', last_p)
            chg = quote.get('change', 0)
            chg_pct = quote.get('changePercent', 0)
            
            prev_v = st.session_state.prev_vols.get(sym, total_vol)
            delta_vol = max(0, total_vol - prev_v) if prev_v > 0 else 0
            st.session_state.prev_vols[sym] = total_vol
            effective_vol = max(last_sz, delta_vol)
            
            curr_k = df_c['K'].iloc[-1]
            curr_d = df_c['D'].iloc[-1]
            prev_k = df_c['K'].iloc[-2] if len(df_c) > 1 else curr_k
            
            if sym in st.session_state.active_positions:
                st.session_state.active_positions[sym]["最新價"] = last_p
            
            is_big_vol = effective_vol >= vol_threshold
            is_price_up = chg > 0
            is_kd_up = (curr_k > curr_d) and (curr_k >= prev_k)
            buy_signal = (sym not in st.session_state.active_positions) and is_big_vol and is_price_up and is_kd_up
            
            is_kd_down = (curr_k < curr_d) and (curr_k < prev_k)
            is_below_avg = (last_p > 0) and (avg_p > 0) and (last_p < avg_p)
            buy_price_held = st.session_state.active_positions[sym]["買進價"] if sym in st.session_state.active_positions else 0
            is_stop_loss = (buy_price_held > 0) and (last_p <= buy_price_held * (1 - stop_loss_pct / 100))

            if sell_mode == "KD向下 或 跌破均價線":
                cond_sell = is_kd_down or is_below_avg
            elif sell_mode == "僅看 KD 轉弱向下":
                cond_sell = is_kd_down
            else:
                cond_sell = is_kd_down and is_below_avg
            sell_signal = (sym in st.session_state.active_positions) and (cond_sell or is_stop_loss)
            
            with col_box:
                st.markdown(f"### {real_name} ({sym})")
                st.metric("最新成交價", f"{last_p}", f"{chg} ({chg_pct}%)")
                st.metric("單筆 / 區間增量", f"{last_sz} / {delta_vol} 張", delta="🔥 爆量!" if is_big_vol else None)
                st.write(f"**當日均價線**：`{avg_p}` ({'站上均價' if last_p >= avg_p else '跌破均價'})")
                st.write(f"**{k_timeframe}分K 指標**：K = `{curr_k}` / D = `{curr_d}`")
                
                if buy_signal:
                    reason_b = f"爆量{effective_vol}張 + KD向上({curr_k}>{curr_d})"
                    st.session_state.active_positions[sym] = {
                        "名稱": real_name,
                        "買進時間": now_str,
                        "買進價": last_p,
                        "最新價": last_p,
                        "買進原因": reason_b
                    }
                    sound_to_play = "buy"
                    st.error(f"🚨 觸發買進！已鎖定死盯賣出點（買價 {last_p}）")
                elif sell_signal:
                    pos = st.session_state.active_positions.pop(sym)
                    buy_p = pos["買進價"]
                    spread = round(last_p - buy_p, 2)
                    ret_pct = round((spread / buy_p) * 100, 2) if buy_p > 0 else 0
                    if is_stop_loss:
                        reason_s = f"強制停損(跌破{stop_loss_pct}%)"
                    elif is_kd_down:
                        reason_s = "KD轉弱向下"
                    else:
                        reason_s = "跌破當日均價線"
                    
                    st.session_state.trade_history.insert(0, {
                        "代號": sym,
                        "名稱": real_name,
                        "買進時間": pos["買進時間"],
                        "買進價": buy_p,
                        "賣出時間": now_str,
                        "賣出價": last_p,
                        "價差(元)": spread,
                        "報酬率(%)": ret_pct,
                        "買進原因": pos["買進原因"],
                        "賣出原因": reason_s
                    })
                    if sound_to_play != "buy":
                        sound_to_play = "sell"
                    st.warning(f"📉 觸發賣出結算！賣價 {last_p}，價差 {spread:+} ({ret_pct:+}%)")
                elif sym in st.session_state.active_positions:
                    st.error("🔒 持倉死盯中（等待KD轉弱、跌破均價或停損）")
                else:
                    st.info("⏳ 盤中監控中...")
        except Exception as e:
            with col_box:
                st.warning(f"{name} ({sym}) 讀取暫時異常：{e}")

if sound_to_play and enable_sound:
    play_alert_sound(sound_to_play)

st.divider()

col_log1, col_log2 = st.columns([3, 1])
with col_log1:
    st.subheader("📋 今日完整買賣配對與賺賠價差結算表")
with col_log2:
    if st.session_state.trade_history:
        df_export = pd.DataFrame(st.session_state.trade_history)
        csv_data = df_export.to_csv(index=False).encode('utf-8-sig')
        st.download_button(
            label="📥 下載損益結算表 (CSV)",
            data=csv_data,
            file_name=f"daytrade_pnl_{date_str}.csv",
            mime="text/csv"
        )

if st.session_state.trade_history:
    df_hist = pd.DataFrame(st.session_state.trade_history)
    total_trades = len(df_hist)
    win_trades = len(df_hist[df_hist["價差(元)"] > 0])
    win_rate = round((win_trades / total_trades) * 100, 1) if total_trades > 0 else 0
    avg_ret = round(df_hist["報酬率(%)"].mean(), 2)
    
    m1, m2, m3 = st.columns(3)
    m1.metric("今日完成配對筆數", f"{total_trades} 筆")
    m2.metric("策略勝率", f"{win_rate}%")
    m3.metric("平均單筆報酬率", f"{avg_ret:+}%")
    
    st.dataframe(df_hist, use_container_width=True, hide_index=True)
else:
    st.caption("目前尚無已結算的買賣配對紀錄（當股票觸發買進並隨後觸發賣出後，會自動計算價差並顯示於此）")

time.sleep(refresh_sec)
st.rerun()
