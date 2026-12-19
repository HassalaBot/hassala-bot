"""Hassala 2.3 Telegram — paper trading using public Kraken market data; Testnet validation separate."""
from __future__ import annotations
import csv
import hashlib
import hmac
import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

BASE = "https://testnet.binance.vision"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
PAPER_SYMBOLS = ("BTC/USD", "ETH/USD")
KRAKEN_PAIRS = {"BTC/USD":"XBTUSD","ETH/USD":"ETHUSD"}
SAR = 3.75  # fixed USD display conversion, not a live FX quote
START = 500 / SAR
FEE = .001
SLIPPAGE = .0005
PRESETS = {"محافظة": (50/SAR, .02, .04), "متوازنة": (100/SAR, .03, .06), "هجومية": (200/SAR, .05, .10)}
INTERVAL = 300_000

class ApiError(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        return None

class Telegram:
    """Telegram messages only; credentials never displayed or logged."""
    def __init__(self, token):
        if not isinstance(token,str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,100}",token):
            raise ApiError("مفتاح Telegram غير صالح")
        self.token=token

    def call(self, method, payload):
        if method not in ("getUpdates","sendMessage","getMe"):
            raise ApiError("طلب Telegram غير مسموح")
        req=urllib.request.Request(
            "https://api.telegram.org/bot"+self.token+"/"+method,
            data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"},
            method="POST")
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=8) as res:
                data=json.load(res)
            if not data.get("ok"):
                raise ApiError("تعذر تنفيذ طلب Telegram")
            return data["result"]
        except urllib.error.HTTPError as e:
            raise ApiError(f"Telegram HTTP {e.code}: تعذر الاتصال") from None
        except (OSError,ValueError,KeyError,TypeError):
            raise ApiError("تعذر الاتصال بـ Telegram") from None

    def pair(self, code):
        updates=self.call("getUpdates",{"limit":100,"timeout":0,"allowed_updates":["message"]})
        now=time.time()
        chats=set()
        for update in updates:
            msg=update.get("message",{})
            chat=msg.get("chat",{})
            if (chat.get("type")=="private" and isinstance(chat.get("id"),int)
                    and chat["id"]>0 and 0<=now-msg.get("date",0)<=600
                    and msg.get("text")==code):
                chats.add(chat["id"])
        if len(chats)!=1:
            raise ApiError("لم نجد رسالة ربط خاصة واحدة خلال آخر 10 دقائق. أرسلي رمز الربط مجددًا.")
        return chats.pop()

    def send(self, chat_id, message):
        if not isinstance(chat_id,int) or chat_id<=0:
            raise ApiError("المحادثة الخاصة غير صالحة")
        return self.call("sendMessage",{"chat_id":chat_id,"text":message})

def trade_message(symbol, log, equity):
    _,side,price,pnl,reason=log
    return (f"حصّالة | {side} افتراضي • {symbol}\n"
            f"سعر التنفيذ المحاكى: {price:,.2f} USD\n"
            + (f"نتيجة الصفقة: {pnl:+.2f} ر.س\n" if side=="بيع" else "")
            + f"السبب: {reason}\nقيمة المحفظة: {equity:,.2f} ر.س\n"
            "محاكاة فقط، لا توجد أوامر حقيقية.")

class Testnet:
    """Hard-coded Testnet host and specific endpoints; no withdraw/live endpoint."""
    __test__ = False
    def __init__(self, key="", secret=""):
        self.key, self.secret = key, secret

    def call(self, path, params=None, method="GET", signed=False):
        allowed = {("GET","/api/v3/time"),("GET","/api/v3/klines"),
                   ("GET","/api/v3/account"),("GET","/api/v3/exchangeInfo"),
                   ("POST","/api/v3/order/test")}
        if (method,path) not in allowed:
            raise ApiError("Endpoint forbidden")
        p = dict(params or {})
        headers = {"Accept":"application/json","User-Agent":"Hassala-Testnet/2.1"}
        if signed:
            if not self.key or not self.secret:
                raise ApiError("Missing Testnet credentials")
            p.update(timestamp=self.call("/api/v3/time")["serverTime"], recvWindow=5000)
            q = urllib.parse.urlencode(p)
            q += "&signature=" + hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
            headers["X-MBX-APIKEY"] = self.key
        else:
            q = urllib.parse.urlencode(p)
        url = BASE + path + ("?" + q if q and method=="GET" else "")
        data = q.encode() if method=="POST" else None
        if data is not None:
            headers["Content-Type"]="application/x-www-form-urlencoded"
        req=urllib.request.Request(url,data=data,headers=headers,method=method)
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=12) as res:
                return json.load(res)
        except urllib.error.HTTPError as e:
            # No signed query, credentials, raw response, or exception repr is shown.
            raise ApiError(f"HTTP {e.code}: رفض الطلب أو تعذر الوصول") from None
        except (OSError, ValueError):
            raise ApiError("تعذر الاتصال ببيئة الاختبار") from None

    def candles(self,symbol,limit=500):
        if symbol not in SYMBOLS or not 20 <= limit <= 1000:
            raise ValueError("Invalid market or limit")
        now=self.call("/api/v3/time")["serverTime"]
        rows=self.call("/api/v3/klines",{"symbol":symbol,"interval":"5m","limit":limit})
        cs=[Candle(int(r[0]),float(r[1]),float(r[4])) for r in rows if int(r[6])<now]
        validate(cs)
        return cs

    def check(self):
        return self.call("/api/v3/account", signed=True)

    def validate_order(self, symbol):
        if symbol not in SYMBOLS:
            raise ValueError("Invalid market")
        # The /order/test endpoint validates but does not send to matching engine.
        return self.call("/api/v3/order/test",{"symbol":symbol,"side":"BUY","type":"MARKET","quoteOrderQty":"26.66"},method="POST",signed=True)

class PublicMarket:
    """Independent public market data. No orders, accounts or credentials."""
    def candles(self, symbol, limit=500):
        if symbol not in KRAKEN_PAIRS or not 20 <= limit <= 719:
            raise ValueError("سوق أو عدد شموع غير صالح")
        query=urllib.parse.urlencode({"pair":KRAKEN_PAIRS[symbol],"interval":5})
        req=urllib.request.Request("https://api.kraken.com/0/public/OHLC?"+query,
                                    headers={"Accept":"application/json","User-Agent":"Hassala-Paper/2.2"})
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=15) as res:
                result=json.load(res)
            if result.get("error"):
                raise ApiError("تعذر جلب بيانات Kraken")
            datasets=[v for k,v in result["result"].items() if k!="last"]
            if len(datasets)!=1:
                raise ValueError("Invalid market payload")
            # The last OHLC row is the current, unfinished candle.
            rows=datasets[0][:-1][-limit:]
            cs=[Candle(int(r[0])*1000,float(r[1]),float(r[4])) for r in rows]
            validate(cs)
            if int(time.time()*1000)-cs[-1].ts>2*INTERVAL+60000:
                raise ApiError("بيانات السوق قديمة؛ تم إيقاف المحاكاة")
            return cs
        except urllib.error.HTTPError as e:
            raise ApiError(f"Kraken HTTP {e.code}: تعذر الاتصال بمصدر البيانات") from None
        except (OSError, KeyError, TypeError, ValueError, IndexError):
            raise ApiError("تعذر جلب شموع مكتملة وصالحة من Kraken") from None

@dataclass(frozen=True)
class Candle:
    ts: int
    open: float
    close: float

def validate(cs):
    if len(cs)<20:
        raise ValueError("Not enough candles")
    for i,c in enumerate(cs):
        if not all(math.isfinite(x) and x>0 for x in (c.open,c.close)):
            raise ValueError("Invalid price")
        if i and c.ts-cs[i-1].ts!=INTERVAL:
            raise ValueError("Missing or duplicate candles")

@dataclass
class Bot:
    size: float
    stop: float
    target: float
    cash: float=START
    qty: float=0
    entry: float=0
    cost: float=0
    last: int|None=None
    pending: str=""
    pending_reason: str=""
    day: int|None=None
    day_start: float=START
    locked: bool=False
    peak: float=START
    drawdown: float=0
    logs: list=field(default_factory=list)
    curve: list=field(default_factory=list)
    price: float=0
    def equity(self, price=None):
        p=self.price if price is None else price
        return self.cash+self.qty*p*(1-FEE-SLIPPAGE)

    def step(self, c, history, fill_at_open=True):
        """Paper execution. Historical signals fill at the next candle's open;
        in forward mode use latest observed close (never pretend an earlier open filled)."""
        if self.last is not None and c.ts<=self.last:
            return
        if self.last is not None and c.ts-self.last!=INTERVAL:
            raise ValueError("Gap: stop and export; not safe to resume")
        self.last=c.ts
        fill=c.open if fill_at_open else c.close
        newday=c.ts//86400000  # UTC
        if newday!=self.day:
            self.day=newday; self.day_start=self.equity(fill); self.locked=False
        if self.equity(fill)<=self.day_start-10/SAR:
            self.locked=True
            self.pending="SELL" if self.qty else ""
            self.pending_reason="حد الخسارة اليومي"
        if self.pending=="BUY" and not self.qty and not self.locked and self.cash>=self.size:
            self.entry=fill*(1+SLIPPAGE)
            self.cost=self.size
            self.qty=self.cost*(1-FEE)/self.entry
            self.cash-=self.cost
            self.logs.append((c.ts,"شراء",self.entry,0,"إشارة اتجاه"))
        elif self.pending=="SELL" and self.qty:
            execution=fill*(1-SLIPPAGE)
            net=self.qty*execution*(1-FEE)
            self.cash+=net
            self.logs.append((c.ts,"بيع",execution,(net-self.cost)*SAR,self.pending_reason))
            self.qty=self.entry=self.cost=0
        self.pending=self.pending_reason=""
        self.price=c.close
        val=self.equity()
        self.peak=max(self.peak,val)
        self.drawdown=max(self.drawdown,1-val/self.peak)
        self.curve.append((c.ts,val*SAR))
        if val<=self.day_start-10/SAR: self.locked=True
        if len(history)<20: return
        fast=sum(history[-5:])/5
        slow=sum(history[-20:])/20
        if self.qty:
            change=c.close/self.entry-1
            reason=("حد الخسارة اليومي" if self.locked else "وقف الخسارة" if change<=-self.stop
                    else "جني الأرباح" if change>=self.target else "انعكاس الاتجاه" if fast<slow else "")
            if reason: self.pending="SELL"; self.pending_reason=reason
        elif not self.locked and self.cash>=self.size and fast>slow:
            self.pending="BUY"

def backtest(cs,preset):
    validate(cs)
    bot=Bot(*PRESETS[preset])
    for i in range(19,len(cs)):
        bot.step(cs[i],[x.close for x in cs[max(0,i-19):i+1]])
    return bot

def export_logs(bot):
    f=io.StringIO()
    w=csv.writer(f);w.writerow(["UTC","العملية","سعر USD","نتيجة البيع SAR","السبب"])
    for ts,side,p,pnl,reason in bot.logs:
        w.writerow([datetime.fromtimestamp(ts/1000,timezone.utc).isoformat(),side,p,pnl if side=="بيع" else "",reason])
    return "\ufeff"+f.getvalue()

def main():
    import streamlit as st
    st.set_page_config(page_title="حصّالة | مختبر التداول",page_icon="◉",layout="centered")
    st.markdown("""<style>
    .stApp {background:#0b1820;color:#e9f5ee}
    [data-testid="stAppViewContainer"] .main {direction:rtl}
    [data-testid="stMainBlockContainer"] {direction:rtl;max-width:740px;padding-top:2rem}
    [data-testid="stMetric"] {background:#142831;border:1px solid #28434a;border-radius:16px;padding:12px}
    [data-testid="stMetricValue"] {font-variant-numeric:tabular-nums}
    </style>""",unsafe_allow_html=True)
    st.title("◉ حصّالة")
    st.caption("حصّالة 2.3 | Kraken + Telegram")
    st.info("أموال افتراضية فقط. أسعار السوق من Kraken دون تسجيل أو مفاتيح. محرك الصفقات لا يرسل أوامر تنفيذ لأي بورصة.")
    ss=st.session_state
    ss.setdefault("running",False);ss.setdefault("bot",None);ss.setdefault("error","")
    ss.setdefault("checked",False)
    ss.setdefault("tg_chat",None);ss.setdefault("tg_error","")
    try:
        tg_token=st.secrets.get("TELEGRAM_BOT_TOKEN","")
        tg_code=st.secrets.get("TELEGRAM_PAIR_CODE","")
    except Exception:
        tg_token=tg_code=""
    # Only a viewer who knows the separately configured pairing password
    # and can send it to the bot can enable alerts in their session.
    tg_ready=bool(tg_token and isinstance(tg_code,str) and len(tg_code)>=12)
    tab, hist, keys, tg=st.tabs(["المحفظة","اختبار تاريخي","الاتصال الآمن","تليجرام"])
    with tg:
        st.subheader("تنبيهات حصّالة على تليجرام")
        st.caption("تصل تنبيهات الشراء والبيع الافتراضي فقط أثناء تشغيل المحاكاة واتصال هذه الجلسة. الربط ليس تشغيلًا دائمًا.")
        if not tg_ready:
            st.info("أضيفي TELEGRAM_BOT_TOKEN و TELEGRAM_PAIR_CODE (12 حرفًا أو أكثر) في Secrets الخاصة بالاستضافة. لا تضيفيهما في GitHub.")
        elif not ss.tg_chat:
            st.markdown("[افتحي بوت حصّالة](https://t.me/HassalaSmartBot) واضغطي Start، ثم أرسلي رمز الربط الذي اخترتيه في Secrets برسالة خاصة.")
            entered=st.text_input("رمز الربط نفسه",type="password",key="tg_pair_input")
            if st.button("ربط وإرسال رسالة اختبار"):
                if not hmac.compare_digest(entered.encode(),tg_code.encode()):
                    st.error("رمز الربط غير مطابق")
                else:
                    try:
                        t=Telegram(tg_token)
                        who=t.call("getMe",{})
                        if who.get("username","").lower()!="hassalasmartbot":
                            raise ApiError("المفتاح لا يخص بوت حصّالة")
                        cid=t.pair(tg_code)
                        t.send(cid,"✅ تم ربط حصّالة! ستصلك تنبيهات الصفقات الافتراضية أثناء تشغيل الجلسة.")
                        ss.tg_chat=cid;ss.tg_error="";st.rerun()
                    except ApiError as e: st.error(str(e))
        else:
            st.success("تم ربط المحادثة الخاصة")
            if st.button("إرسال تقرير المحفظة الآن"):
                try:
                    b=ss.bot
                    value=b.equity()*SAR if b else 500
                    Telegram(tg_token).send(ss.tg_chat,f"حصّالة | تقرير تجريبي\nقيمة المحفظة: {value:,.2f} ر.س\nالنتيجة: {value-500:+.2f} ر.س\nالحالة: "+("نشط" if ss.running else "متوقف"))
                    st.success("تم إرسال التقرير")
                except ApiError as e: st.error(str(e))
            if st.button("فصل تليجرام"):
                ss.tg_chat=None;ss.tg_error="";st.rerun()
        if ss.tg_error: st.warning(ss.tg_error)
    with keys:
        st.subheader("مفاتيح Binance Testnet (اختياري)")
        st.warning("اتصال بايننس منفصل عن المحاكاة. إذا رفض السيرفر الاتصال، لا تضيفي المفاتيح. لا تحتاجينها لتشغيل المحفظة.")
        st.write("أضيفي المفتاحين في Secrets بإعدادات الاستضافة، وليس هنا أو في GitHub.")
        try:
            k=st.secrets.get("BINANCE_TESTNET_API_KEY","")
            s=st.secrets.get("BINANCE_TESTNET_API_SECRET","")
        except Exception:
            k=s=""
        st.caption("تم العثور على إعدادات الاتصال" if k and s else "لم يتم إدخال المفاتيح بعد")
        if st.button("فحص الاتصال بالحساب",disabled=not(k and s)):
            try:
                a=Testnet(k,s).check();ss.checked=True
                st.success("اتصال الحساب التجريبي ناجح")
                st.caption("الرصيد المعروض في المحفظة افتراضي مستقل عن رصيد Testnet.")
            except ApiError as e:
                ss.checked=False;st.error(str(e))
        if st.button("التحقق من أمر شراء تجريبي دون تنفيذه",disabled=not(k and s and ss.checked)):
            try:
                Testnet(k,s).validate_order("BTCUSDT")
                st.success("تم قبول اختبار صحة الأمر. لم تُنفذ أي صفقة.")
            except ApiError as e: st.error(str(e))
    with hist:
        st.subheader("اختبار الاستراتيجيات")
        hsym=st.selectbox("السوق",PAPER_SYMBOLS,key="hsym")
        st.caption("آخر ما يصل إلى 719 شمعة مكتملة من Kraken (حوالي 2.5 يوم)، اختبار افتراضي لا يثبت الربحية.")
        if st.button("قارن الاستراتيجيات"):
            try:
                cs=PublicMarket().candles(hsym,719)
                ss.hist=(hsym,cs,[(n,backtest(cs,n)) for n in PRESETS])
            except (ApiError,ValueError) as e: st.error(str(e))
        if "hist" in ss:
            sym,cs,results=ss.hist
            st.caption(f"{sym} | {len(cs)} شمعة مغلقة، نتائج سابقة وليست توقعًا.")
            st.dataframe([{"الاستراتيجية":n,"القيمة (ر.س)":round(b.equity()*SAR,2),
                         "العائد %":round((b.equity()/START-1)*100,2),"أكبر تراجع %":round(b.drawdown*100,2),
                         "الصفقات المغلقة":sum(x[1]=="بيع" for x in b.logs)} for n,b in results],hide_index=True)
    with tab:
        sym=st.selectbox("العملة",PAPER_SYMBOLS,disabled=ss.bot is not None)
        preset=st.selectbox("المخاطرة",list(PRESETS),index=1,disabled=ss.bot is not None)
        st.caption("شموع 5 دقائق، رسوم افتراضية 0.1% لكل اتجاه، انزلاق 0.05%، 3.75 ر.س لكل دولار للعرض فقط. مصدر البيانات Kraken.")
        c1,c2=st.columns(2)
        if c1.button("▶ تشغيل",disabled=ss.running or ss.bot is not None,use_container_width=True):
            try:
                cs=PublicMarket().candles(sym,60)
                ss.bot=Bot(*PRESETS[preset])
                ss.bot.last=cs[-1].ts
                ss.bot.price=cs[-1].close
                ss.bot.curve=[(cs[-1].ts,500)]
                ss.bot.day=cs[-1].ts//86400000
                ss.running=True;ss.error="";st.rerun()
            except (ApiError,ValueError) as e: st.error(str(e))
        if c2.button("■ إيقاف",disabled=not ss.running,use_container_width=True):
            ss.running=False;st.rerun()
        st.caption("التشغيل أثناء بقاء الجلسة متصلة. الإيقاف يجمد الصفقات الافتراضية؛ لا توجد أوامر مفتوحة في المنصة.")
        @st.fragment(run_every=30 if ss.running else None)
        def panel():
            b=ss.bot
            if ss.running and b:
                try:
                    cs=PublicMarket().candles(sym,60)
                    fresh=[c for c in cs if c.ts>b.last]
                    if len(fresh)>1: raise ValueError("انقطع التحديث؛ تم إيقاف التداول بدل تخمين تنفيذ صفقات فائتة.")
                    if fresh:
                        before=len(b.logs)
                        b.step(fresh[0],[c.close for c in cs[-20:]],fill_at_open=False)
                        if ss.tg_chat and tg_ready:
                            for log in b.logs[before:]:
                                try:
                                    Telegram(tg_token).send(ss.tg_chat,trade_message(sym,log,b.equity()*SAR))
                                    ss.tg_error=""
                                except ApiError as e:
                                    ss.tg_error="تعذر إرسال التنبيه: "+str(e)
                except (ApiError,ValueError) as e:
                    ss.error=str(e);ss.running=False
                    st.rerun()
            if ss.error: st.error(ss.error)
            st.caption("نشط" if ss.running else "متوقف")
            e=b.equity()*SAR if b else 500
            st.metric("قيمة المحفظة الافتراضية",f"{e:,.2f} ر.س",f"{e-500:+.2f} ر.س")
            a,d=st.columns(2)
            a.metric("الرصيد النقدي",f"{(b.cash*SAR if b else 500):.2f} ر.س")
            d.metric("أكبر تراجع",f"{(b.drawdown*100 if b else 0):.2f}%")
            if b:
                st.caption("صفقة افتراضية مفتوحة" if b.qty else "لا توجد صفقة مفتوحة")
                if b.locked: st.warning("معلق بسبب حد الخسارة اليومي المستهدف")
                st.line_chart([v for _,v in b.curve],x_label="الشموع",y_label="ريال افتراضي")
                st.dataframe([{"العملية":side,"سعر USD":p,"النتيجة (ر.س)":round(pl,3) if side=="بيع" else None,"السبب":r} for _,side,p,pl,r in reversed(b.logs[-30:])],hide_index=True)
                st.download_button("حفظ سجل CSV",export_logs(b),"hassala-trades.csv","text/csv")
        panel()
        if ss.bot is not None and not ss.running and st.button("بدء تجربة جديدة (مسح الجلسة)"):
            ss.bot=None;ss.error="";st.rerun()
        st.warning("السجل في ذاكرة الجلسة؛ صدّريه قبل إغلاق الصفحة. حد الخسارة والوقف أهداف وليست ضمانًا.")
if __name__=="__main__":
    main()
