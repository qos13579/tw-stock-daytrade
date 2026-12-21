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
st.title("🚀 台股全市場海選 + 死盯買賣點與自動損益結算")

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

default_key = ""
try:
    default_key = st.secrets.get("FUGLE_API_KEY", "")
except Exception:
    pass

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
    custom_watchlist = st.text_input("📌 盤前自選預備名單 (代號用逗號隔開，選填)", placeholder="例如: 2317, 3260, 8234")
    min_change_pct = st.number_input("全市場海選：最低漲幅 (%)", value=1.5, step=0.5)
    max_change_pct = st.number_input("全市場海選：最高漲幅 (% 排除漲停)", value=9.5, step=0.5)
    min_total_vol = st.number_input("全市場海選：最低總成交量 (張)", value=2000, step=500)
    top_n = st.slider("自動鎖定前幾名強勢股", min_value=1, max_value=4, value=3)
    st.divider()
    vol_threshold = st.number_input("買進觸發：單筆或區間爆量門檻 (張)", min_value=1, value=10)
    sell_mode = st.selectbox("賣出觸發條件", options=["KD向下 或 跌破均價線", "僅看 KD 轉弱向下", "KD向下 且 跌破均價線"], index=0)
    k_timeframe = st.selectbox("KD 計算週期 (分K)", options=["1", "5", "15"], index=1)
    refresh_sec = st.slider("畫面更新頻率 (秒)", min_value=5, max_value=15, value=6)
    
    st.divider()
    if st.button("🗑️ 清空持倉與結算紀錄"):
        st.session_state.active_positions = {}
        st.session_state.trade_history = []
        st.rerun()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}
def fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol):
    candidates = []
    yh_prefix = "https://yahoo.com"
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
    candidates = []
    source_name = "證交所/櫃買即時快照"
    twse_url = "https://twse.com.tw"
    tpex_url = "https://tpex.org.tw"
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


