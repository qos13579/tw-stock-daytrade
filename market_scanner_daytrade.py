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

st.set_page_config(page_title="台股全市場當沖掃描與KD監控", layout="wide")
st.title("🚀 台股全市場自動海選 + 當沖買賣點與 KD 監控看板")

@st.cache_data
def generate_wav_sound(mode="buy"):
    sample_rate = 44100
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        if mode == "buy":
            # 買進：高音叮咚 (880Hz -> 1174Hz)
            freqs = [(880, 0.22), (1174.66, 0.40)]
        else:
            # 賣出：低音雙響 (523Hz -> 392Hz)
            freqs = [(523.25, 0.22), (392.00, 0.40)]
        for freq, dur in freqs:
            for i in range(int(sample_rate * dur)):
                t = i / sample_rate
                env = math.exp(-t * 7)
                val = int(32767 * 0.6 * env * math.sin(2 * math.pi * freq * t))
                wf.writeframes(struct.pack('<h', val))
    return base64.b64encode(buf.getvalue()).decode()

def play_alert_sound(mode="buy"):
    b64_wav = generate_wav_sound(mode)
    audio_html = f"""
        <audio autoplay="true">
            <source src="data:audio/wav;base64,{b64_wav}" type="audio/wav">
        </audio>
    """
    st.markdown(audio_html, unsafe_allow_html=True)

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
    min_change_pct = st.number_input("全市場海選：最低漲幅 (%)", value=2.0, step=0.5)
    max_change_pct = st.number_input("全市場海選：最高漲幅 (% 排除漲停)", value=9.5, step=0.5)
    min_total_vol = st.number_input("全市場海選：最低總成交量 (張)", value=3000, step=1000)
    top_n = st.slider("自動鎖定前幾名強勢股", min_value=1, max_value=5, value=3)
    st.divider()
    vol_threshold = st.number_input("買進觸發：單筆大單門檻 (張)", min_value=1, value=10)
    sell_mode = st.selectbox("賣出觸發條件", options=["KD向下 或 跌破均價線", "KD向下 且 跌破均價線"], index=0)
    k_timeframe = st.selectbox("KD 計算週期 (分K)", options=["1", "5", "15"], index=1)
    refresh_sec = st.slider("畫面更新頻率 (秒)", min_value=4, max_value=15, value=5)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}

def fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol):
    candidates = []
    urls = [
        "https://yahoo.com",
        "https://yahoo.com"
    ]
    for url in urls:
        try:
            res = requests.get(url, headers=HEADERS, timeout=6).json()
            items = res.get("list", [])
            for item in items:
                sym_raw = item.get("symbol", "")
                code = sym_raw.split(".")[0]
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
    
    try:
        res = requests.get(twse_url, headers=HEADERS, verify=False, timeout=5).json()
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

    if not candidates:
        candidates = fetch_yahoo_tw_hot_stocks(min_pct, max_pct, min_vol)
        if candidates:
            source_name = "Yahoo股市海外備援源"

    if not candidates:
        return pd.DataFrame(), source_name
    
    df = pd.DataFrame(candidates).drop_duplicates(subset=["代號"])
    df = df.sort_values(by=["總量(張)", "漲幅(%)"], ascending=[False, False]).head(limit)
    return df, source_name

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

if "alerts" not in st.session_state:
    st.session_state.alerts = []
if "last_scan_time" not in st.session_state:
    st.session_state.last_scan_time = 0
if "df_top" not in st.session_state:
    st.session_state.df_top = pd.DataFrame()
if "data_source" not in st.session_state:
    st.session_state.data_source = ""

now_ts = time.time()
now_tw = datetime.datetime.now(TW_TZ)
now_str = now_tw.strftime("%H:%M:%S")

if now_ts - st.session_state.last_scan_time > 30 or st.session_state.df_top.empty:
    st.session_state.df_top, st.session_state.data_source = scan_full_market(
        min_change_pct, max_change_pct, min_total_vol, limit=top_n
    )
    st.session_state.last_scan_time = now_ts

df_top = st.session_state.df_top
data_source = st.session_state.data_source
sound_to_play = None

st.subheader(f"📊 全市場自動海選：今日強勢活躍標的 (台灣時間 {now_str} | 來源：{data_source})")
if df_top.empty:
    st.info("目前尚無符合條件標的（非盤中時段或條件較嚴格），請稍候或調低左側篩選門檻。")
else:
    st.dataframe(df_top, use_container_width=True, hide_index=True)
    
    st.subheader("🎯 鎖定標的即時單量、均價線與 KD 監控")
    cols = st.columns(len(df_top))
    
    for idx, row in df_top.reset_index(drop=True).iterrows():
        sym = row["代號"]
        name = row["名稱"]
        try:
            quote = client.stock.intraday.quote(symbol=sym)
            candles = client.stock.intraday.candles(symbol=sym, timeframe=k_timeframe)
            
            df_c = pd.DataFrame(candles['data'])
            df_c = calc_kd(df_c)
            
            last_p = quote.get('lastPrice', 0)
            last_sz = quote.get('lastSize', 0)
            avg_p = quote.get('avgPrice', last_p)  # 當日成交均價線 (VWAP)
            chg = quote.get('change', 0)
            chg_pct = quote.get('changePercent', 0)
            
            curr_k = df_c['K'].iloc[-1]
            curr_d = df_c['D'].iloc[-1]
            prev_k = df_c['K'].iloc[-2] if len(df_c) > 1 else curr_k
            
            # 買進條件：大單 + 股價上漲 + KD向上
            is_big_vol = last_sz >= vol_threshold
            is_price_up = chg > 0
            is_kd_up = (curr_k > curr_d) and (curr_k > prev_k)
            buy_signal = is_big_vol and is_price_up and is_kd_up
            
            # 賣出/停損條件：KD向下 或 跌破均價線
            is_kd_down = (curr_k < curr_d) and (curr_k < prev_k)
            is_below_avg = (last_p > 0) and (avg_p > 0) and (last_p < avg_p)
            if sell_mode == "KD向下 或 跌破均價線":
                sell_signal = is_kd_down or is_below_avg
            else:
                sell_signal = is_kd_down and is_below_avg
            
            with cols[idx]:
                st.markdown(f"### {name} ({sym})")
                st.metric("最新成交價", f"{last_p}", f"{chg} ({chg_pct}%)")
                st.metric("最新單筆單量", f"{last_sz} 張", delta="🔥 大單!" if is_big_vol else None)
                st.write(f"**當日均價線**：`{avg_p}` ({'站上均價' if last_p >= avg_p else '跌破均價'})")
                st.write(f"**{k_timeframe}分K 指標**：K = `{curr_k}` / D = `{curr_d}`")
                
                if buy_signal:
                    alert_msg = f"🔥 [買進] {now_str} 【{name} ({sym})】價 {last_p}、爆單 {last_sz} 張、KD 向上 ({curr_k}>{curr_d})"
                    st.error("🚨 符合買入當沖條件！")
                    if not st.session_state.alerts or st.session_state.alerts[0] != alert_msg:
                        st.session_state.alerts.insert(0, alert_msg)
                        sound_to_play = "buy"
                elif sell_signal:
                    reason = "KD轉弱向下" if is_kd_down else "跌破當日均價線"
                    alert_msg = f"📉 [賣出] {now_str} 【{name} ({sym})】價 {last_p} (均價 {avg_p})、原因：{reason}"
                    st.warning(f"⚠️ 觸發賣出/停損提醒（{reason}）")
                    if not st.session_state.alerts or st.session_state.alerts[0] != alert_msg:
                        st.session_state.alerts.insert(0, alert_msg)
                        if sound_to_play != "buy":
                            sound_to_play = "sell"
                else:
                    st.info("⏳ 盤中監控中...")
        except Exception as e:
            with cols[idx]:
                st.warning(f"{name} ({sym}) 讀取暫時異常：{e}")

if sound_to_play and enable_sound:
    play_alert_sound(sound_to_play)

st.divider()
st.subheader("🚨 今日盤中買賣點提醒紀錄")
if st.session_state.alerts:
    for a in st.session_state.alerts[:20]:
        st.write(a)
else:
    st.caption("尚無觸發紀錄")

time.sleep(refresh_sec)
st.rerun()
