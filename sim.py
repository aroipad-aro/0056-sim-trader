#!/usr/bin/env python3
"""0056 收盤後模擬交易；執行時只使用 Python 標準函式庫。"""
import argparse
import copy
import json
import math
import re
import ssl
import sys
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

START = '2026-12-05'
INITIAL_CASH = 60000.0
FEE_RATE = 0.001425
MIN_FEE = 1.0
SELL_TAX = 0.001
TAKE_PROFIT = 1.05
WEAK_PROFIT = 1.02
STOP_LOSS = 0.94
MA_STOP = 0.97
REBOUND_BIAS = -0.05
REBOUND_KD = 20
REBOUND_TAKE_PROFIT = 1.035
REBOUND_STOP_LOSS = 0.96
REBOUND_MAX_DAYS = 10
REBOUND_TIME_PROFIT = 1.01
KD_WINDOW = 9
KD_SMOOTH = 3
KD_BUY = 40
KD_SELL = 75
MA_WINDOWS = (5, 20, 60)
BB_WINDOW = 20
BB_SIGMA = 2
OVERNIGHT_WEIGHTS = {'^SOX': 0.4, '^GSPC': 0.3, 'TSM': 0.3}
OVERNIGHT_THRESHOLD = 1.5
ZONE_SHIFT = 0.005
ZONE_WIDTH = 0.005
OPEN_SUPPORT = 0.5
BUY_CHASE_LIMIT = 0.005
TZ = ZoneInfo('Asia/Taipei')
NY = ZoneInfo('America/New_York')
ROOT = Path(__file__).resolve().parent
YAHOO = 'https://query1.finance.yahoo.com/v8/finance/chart/0056.TW?range=2y&interval=1d&events=div'
DIV_URL = 'https://www.twse.com.tw/rwd/zh/ETF/etfDiv?response=json&stkNo=0056'


def money(value):
    return float(Decimal(str(value)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def fee(amount):
    return rounded_fee(max(MIN_FEE, amount * FEE_RATE))


def rounded_fee(value):
    return float(Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def tick(price):
    step = Decimal('0.01') if price < 50 else Decimal('0.05')
    return float((Decimal(str(price)) / step).quantize(Decimal('1'), rounding=ROUND_HALF_UP) * step)


def fetch(url):
    # macOS 的 python.org Python 可能尚未裝憑證，改載系統憑證但絕不停用驗證。
    ca = Path('/etc/ssl/cert.pem')
    ctx = ssl.create_default_context(cafile=str(ca) if ca.exists() else None)
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), context=ctx, timeout=30) as response:
                return json.load(response)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def roc_date(value):
    y, m, d = map(int, re.findall(r'\d+', value)[:3])
    return date(y + 1911 if y < 1911 else y, m, d).isoformat()


def closed_day(day, now):
    # 當日尚未收盤時不納入，避免把盤中行情標成收盤。
    return day < now.date().isoformat() or (day == now.date().isoformat() and (now.hour, now.minute) >= (13, 30))


def load_prices(now=None):
    now = now or datetime.now(TZ)
    warnings = []
    try:
        result = fetch(YAHOO)['chart']['result'][0]
        quote = result['indicators']['quote'][0]
        rows = []
        for i, stamp in enumerate(result['timestamp']):
            day = datetime.fromtimestamp(stamp, TZ).date().isoformat()
            if not closed_day(day, now) or any(quote[key][i] is None for key in ('open', 'high', 'low', 'close')):
                continue
            rows.append(dict(date=day, **{key: round(quote[key][i], 4) for key in ('open', 'high', 'low', 'close')}, volume=int(quote['volume'][i] or 0)))
        dividends = sorted([{'date': datetime.fromtimestamp(e['date'], TZ).date().isoformat(), 'amount': e['amount']} for e in result.get('events', {}).get('dividends', {}).values()], key=lambda e: e['date'])
        source = 'Yahoo Finance chart API'
        if len(rows) < 60:
            raise ValueError('行情不足 60 筆')
    except Exception as error:
        warnings.append(f'Yahoo 失敗（{type(error).__name__}），已改用證交所逐月資料。')
        rows = []
        begin = now.date() - timedelta(days=731)
        # 保持起始日前至少一季的指標暖機資料。
        begin = min(begin, date.fromisoformat(START) - timedelta(days=150))
        month = begin.replace(day=1)
        while month <= now.date():
            url = f'https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={month:%Y%m%d}&stockNo=0056'
            payload = fetch(url)
            if payload.get('stat') != 'OK':
                raise ValueError(f'證交所 {month:%Y-%m} 回傳異常，停止更新以免漏資料')
            for raw in payload['data']:
                day = roc_date(raw[0])
                if not closed_day(day, now):
                    continue
                try:
                    values = [float(raw[j].replace(',', '')) for j in (3, 4, 5, 6)]
                except ValueError:
                    continue
                rows.append(dict(date=day, **dict(zip(('open', 'high', 'low', 'close'), values)), volume=int(raw[1].replace(',', ''))))
            month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
            time.sleep(0.15)
        payload = fetch(DIV_URL + f'&startDate={begin:%Y%m%d}&endDate={now:%Y%m%d}')
        if payload.get('status') != 'ok' or 'data' not in payload:
            raise ValueError('證交所配息資料不可用，停止以免錯算除息')
        dividends = sorted([{'date': roc_date(r[2]), 'amount': float(r[5]), 'payment_date': roc_date(r[4])} for r in payload['data'] if r[0] == '0056'], key=lambda e: e['date'])
        source = 'TWSE STOCK_DAY + ETF etfDiv'
    rows = sorted({r['date']: r for r in rows}.values(), key=lambda r: r['date'])
    if not rows or rows[0]['date'] >= START:
        raise ValueError('缺少模擬起始日前資料，不覆寫既有成果')
    for row in rows:
        if not (0 < row['low'] <= min(row['open'], row['close']) <= max(row['open'], row['close']) <= row['high']):
            raise ValueError(f"行情不合理：{row['date']}")
    return {'source': source, 'prices': rows, 'dividends': [d for d in dividends if rows[0]['date'] <= d['date'] <= now.date().isoformat()], 'warnings': warnings}


def indicators(rows, dividends):
    # 只累加當天以前已發生的股息；等同逐日向後還原，不使用未來事件。
    events = {e['date']: e['amount'] for e in dividends}
    cumulative = 0.0
    adjusted = []
    output = []
    k = d = 50.0
    for row in rows:
        cumulative += events.get(row['date'], 0)
        adjusted.append({key: row[key] + cumulative for key in ('open', 'high', 'low', 'close')})
        item = dict(row, cumulative_dividend=cumulative, k=None, d=None)
        for period in MA_WINDOWS:
            item[f'ma{period}'] = sum(x['close'] for x in adjusted[-period:]) / period - cumulative if len(adjusted) >= period else None
        item['bb_upper'] = item['bb_lower'] = None
        if len(adjusted) >= BB_WINDOW:
            closes = [x['close'] for x in adjusted[-BB_WINDOW:]]
            mean = sum(closes) / BB_WINDOW
            std = math.sqrt(sum((x - mean) ** 2 for x in closes) / BB_WINDOW)
            item['bb_upper'], item['bb_lower'] = mean + BB_SIGMA * std - cumulative, mean - BB_SIGMA * std - cumulative
        if len(adjusted) >= KD_WINDOW:
            low = min(x['low'] for x in adjusted[-KD_WINDOW:])
            high = max(x['high'] for x in adjusted[-KD_WINDOW:])
            rsv = (adjusted[-1]['close'] - low) / (high - low) * 100 if high > low else 50
            k = (k * (KD_SMOOTH - 1) + rsv) / KD_SMOOTH
            d = (d * (KD_SMOOTH - 1) + k) / KD_SMOOTH
            item['k'], item['d'] = k, d
        output.append(item)
    return output


def read_cache(name, default):
    path = ROOT / 'data' / f'{name}.json'
    return json.loads(path.read_text()) if path.exists() else default


def load_auxiliary(stage, now):
    intraday = read_cache('intraday_0056', {})
    overnight = read_cache('overnight', {symbol: {} for symbol in OVERNIGHT_WEIGHTS})
    warnings = []
    requests = []
    if stage in ('open', 'all'):
        requests.append(('0056.TW', '60d', '30m'))
    if stage in ('premarket', 'all'):
        requests += [(symbol, '2y', '1d') for symbol in OVERNIGHT_WEIGHTS]
    for symbol, span, interval in requests:
        try:
            url = f'https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={span}&interval={interval}'
            result = fetch(url)['chart']['result'][0]
            quote = result['indicators']['quote'][0]
            for i, stamp in enumerate(result['timestamp']):
                if symbol == '0056.TW':
                    start = datetime.fromtimestamp(stamp, TZ)
                    end = start + timedelta(minutes=30)
                    if end > now or any(quote[k][i] is None for k in ('open', 'high', 'low', 'close')):
                        continue
                    row = {k: round(quote[k][i], 4) for k in ('open', 'high', 'low', 'close')}
                    row.update(timestamp=stamp, date=start.date().isoformat(), time=start.strftime('%H:%M'), available_at=end.isoformat())
                    intraday[str(stamp)] = row
                else:
                    opening = datetime.fromtimestamp(stamp, NY)
                    # Yahoo 日線時間是開盤；以紐約 16:00 收盤後才可使用（含夏令時間）。
                    end = opening.replace(hour=16, minute=0, second=0, microsecond=0).astimezone(TZ)
                    close = quote['close'][i]
                    if close is None or end > now:
                        continue
                    overnight.setdefault(symbol, {})[str(stamp)] = dict(timestamp=stamp, date=opening.date().isoformat(), close=round(close, 6), available_at=end.isoformat())
        except Exception as error:
            warnings.append(f'{symbol} 新資料取得失敗（{type(error).__name__}），保留快取；缺資料不交易。')
    return intraday, overnight, warnings


def premarket(overnight, target, analysis):
    cutoff = datetime.fromisoformat(target + 'T08:45:00').replace(tzinfo=TZ)
    components = {}
    for symbol in OVERNIGHT_WEIGHTS:
        rows = sorted((r for r in overnight.get(symbol, {}).values() if datetime.fromisoformat(r['available_at']) <= cutoff), key=lambda r: r['available_at'])
        # 遇休市可以沿用最近收盤；超過四個日曆日則拒用過期行情。
        if len(rows) < 2 or (cutoff - datetime.fromisoformat(rows[-1]['available_at'])).total_seconds() > 4 * 86400:
            return dict(date=target, ready=False, reason='隔夜行情資料不足，不動作', score=None, components={})
        components[symbol] = dict(change_pct=(rows[-1]['close'] / rows[-2]['close'] - 1) * 100, close=rows[-1]['close'], available_at=rows[-1]['available_at'])
    score = sum(components[s]['change_pct'] * w for s, w in OVERNIGHT_WEIGHTS.items())
    buy_zone, sell_zone = list(analysis['buy_zone']), list(analysis['sell_zone'])
    reason = '隔夜中性，維持預計價區'
    if score <= -OVERNIGHT_THRESHOLD:
        buy_zone = [tick(x * (1 - ZONE_SHIFT)) for x in buy_zone]
        reason = '隔夜偏弱，買價區下調 0.5%，賣出傾向加強'
    elif score >= OVERNIGHT_THRESHOLD:
        sell_zone = [tick(x * (1 + ZONE_SHIFT)) for x in sell_zone]
        reason = '隔夜偏強，賣價區上調 0.5%，買進較積極'
    return dict(date=target, ready=True, reason=reason, score=score, components=components, buy_zone=buy_zone, sell_zone=sell_zone)


def close_analysis(day, previous, position):
    side, stop, reason = '觀望', False, '未符合進場條件，保留現金' if not position else '未達出場條件，續抱觀察'
    kind = position.get('type', '順勢') if position else None
    golden = previous['k'] is not None and day['k'] is not None and previous['k'] <= previous['d'] and day['k'] > day['d']
    dead = previous['k'] is not None and day['k'] is not None and previous['k'] >= previous['d'] and day['k'] < day['d'] and day['k'] > KD_SELL
    bias20 = day['close'] / day['ma20'] - 1 if day['ma20'] else None
    if not position:
        # 同時成立時先歸類順勢，讓原策略的出場規則維持一致。
        if day['ma60'] is not None and day['close'] > day['ma60'] and ((golden and day['k'] < KD_BUY) or (day['bb_lower'] is not None and day['close'] <= day['bb_lower'])):
            side, kind, reason = '買', '順勢', '站上季線，KD 低檔金叉' if golden and day['k'] < KD_BUY else '站上季線，碰到布林下緣'
        elif (bias20 is not None and bias20 <= REBOUND_BIAS) or (golden and day['k'] < REBOUND_KD):
            side, kind, reason = '買', '反彈', f'跌深反彈：MA20 乖離 {bias20:.2%}' if bias20 is not None and bias20 <= REBOUND_BIAS else '跌深反彈：KD K<20 黃金交叉'
    else:
        economic = day['close'] + day['cumulative_dividend'] - position['entry_cumulative_dividend']
        if kind == '反彈':
            if economic <= position['price'] * REBOUND_STOP_LOSS:
                side, stop, reason = '賣', True, '反彈含息虧損達 4%，09:30 直接停損'
            elif economic >= position['price'] * REBOUND_TAKE_PROFIT:
                side, reason = '賣', '反彈含息獲利達 3.5% 停利'
            elif position.get('holding_days', 0) > REBOUND_MAX_DAYS and economic >= position['price'] * REBOUND_TIME_PROFIT:
                side, reason = '賣', '反彈持有超過 10 個交易日且含息獲利達 1%'
        elif day['ma60'] is not None:
            if economic <= position['price'] * STOP_LOSS or day['close'] <= day['ma60'] * MA_STOP:
                side, stop, reason = '賣', True, '還原除息後觸及停損，09:30 直接賣出'
            elif economic >= position['price'] * TAKE_PROFIT:
                side, reason = '賣', '還原除息後達 5% 停利'
            elif dead and economic >= position['price'] * WEAK_PROFIT:
                side, reason = '賣', 'KD 高檔轉弱且含息價差達 2%'
    bias = '偏多' if side == '買' else '偏空' if side == '賣' else '中性'
    return dict(date=day['date'], side=side, type=kind, bias=bias, bias20=bias20, stop=stop, reason=reason, buy_zone=[tick(day['close'] * (1-ZONE_WIDTH)), tick(day['close'])], sell_zone=[tick(day['close']), tick(day['close'] * (1+ZONE_WIDTH))])


def open_decision(analysis, pre, bar, position, previous, cumulative):
    if bar is None:
        return dict(side='觀望', reason='資料不足，不動作：缺 09:00～09:30 的 30 分 K', price=None)
    price = bar['close']
    # 即使昨收尚未停損，09:30 跳空下跌仍先檢查；季線只取昨收值並扣當日已知股息。
    stop = False
    if position:
        economic = price + cumulative - position['entry_cumulative_dividend']
        if position.get('type', '順勢') == '反彈':
            stop = economic <= position['price'] * REBOUND_STOP_LOSS
        else:
            stop = economic <= position['price'] * STOP_LOSS or (previous['ma60'] is not None and price <= (previous['ma60'] - (cumulative - previous['cumulative_dividend'])) * MA_STOP)
    if position and (analysis['stop'] or stop):
        return dict(side='賣', reason='觸及停損，09:30 不等型態全數賣出', price=price)
    if not pre['ready']:
        return dict(side='觀望', reason=pre['reason'], price=price)
    upper_half = price >= bar['low'] + (bar['high'] - bar['low']) * OPEN_SUPPORT
    if not position and analysis['side'] == '買':
        ceiling = pre['buy_zone'][1] * (1 + BUY_CHASE_LIMIT if pre['score'] >= OVERNIGHT_THRESHOLD else 1)
        if upper_half and price <= ceiling:
            return dict(side='買', reason='收盤偏多；開盤半小時收在上半部有撐，價格未超過買價上限', price=price)
    if position and analysis['side'] == '賣':
        # 隔夜偏弱時直接提高出場優先度；否則等價區或上半小時轉弱。
        if pre['score'] <= -OVERNIGHT_THRESHOLD or price >= pre['sell_zone'][0] or not upper_half:
            return dict(side='賣', reason='收盤偏空；隔夜偏弱、到達賣價區或開盤半小時轉弱', price=price)
    return dict(side='觀望', reason='三段條件未同時符合，維持現金或原持倉', price=price)


def next_weekday(day):
    target = date.fromisoformat(day) + timedelta(days=1)
    while target.weekday() >= 5:
        target += timedelta(days=1)
    return target.isoformat()


def initial_equity():
    """開帳後尚無交易日時，只顯示本金基準，不回放開帳前的交易。"""
    return dict(date=START, cash=INITIAL_CASH, market_value=0.0, assets=INITIAL_CASH,
                realized_pnl=0.0, unrealized_pnl=0.0, dividends=0.0)


def simulate(payload, intraday=None, overnight=None, now=None, stage='all'):
    now = now or datetime.now(TZ)
    intraday, overnight = intraday or {}, overnight or {}
    days = indicators([r for r in payload['prices'] if closed_day(r['date'], now)], payload['dividends'])
    by_date = {r['date']: r for r in days}
    bars = {r['date']: r for r in intraday.values() if r['time'] == '09:00' and datetime.fromisoformat(r['available_at']) <= now}
    date_set = set(by_date) | set(bars)
    if now.weekday() < 5 and (now.hour, now.minute) >= (9, 30):
        date_set.add(now.date().isoformat())
    dates = sorted(date_set)
    cash, position, realized, dividends_total = INITIAL_CASH, None, 0.0, 0.0
    records, signals, fills, history, sessions, closed = [], [], [], [], [], []
    analyses = {}
    events = {e['date']: e['amount'] for e in payload['dividends']}
    previous = None
    cumulative = 0
    for target in dates:
        day = by_date.get(target)
        if target >= START and previous:
            analysis = analyses[previous['date']]
            if position and (day or target in bars):
                position['holding_days'] += 1
            cumulative = previous['cumulative_dividend'] + events.get(target, 0)
            if position and events.get(target):
                amount = money(events[target] * position['shares'])
                cash, dividends_total = money(cash + amount), money(dividends_total + amount)
                position['dividends'] = money(position['dividends'] + amount)
                r = dict(date=target, action='配息', price=events[target], shares=position['shares'], type=position['type'], amount=amount, pnl=amount, reason='按昨收持股計入除息日股息')
                records.append(r)
                fills.append(r)
            pre = premarket(overnight, target, analysis)
            decision = open_decision(analysis, pre, bars.get(target), position, previous, cumulative)
            session = dict(date=target, close=copy.deepcopy(analysis), premarket=pre, decision=decision, bar=bars.get(target))
            sessions.append(session)
            r = dict(date=target, action=decision['side'], price=decision['price'], shares=0, type=position['type'] if position else analysis['type'], amount=None, pnl=None, reason=decision['reason'], time='09:30', basis=copy.deepcopy(session), signal_date=previous['date'])
            shares = position['shares'] if position else 0
            if decision['side'] == '買':
                shares = math.floor(cash / (decision['price'] * (1 + FEE_RATE)))
                # 最低費用與整元四捨五入後仍不可透支。
                while shares and money(decision['price'] * shares + fee(decision['price'] * shares)) > cash:
                    shares -= 1
                if not shares:
                    r.update(action='取消', side='買', reason='現金不足一股與手續費')
                    decision.update(side='取消', reason=r['reason'])
            if r['action'] in ('買', '賣'):
                price = r['price']
                gross, commission = money(price * shares), fee(price * shares)
                tax = rounded_fee(gross * SELL_TAX) if r['action'] == '賣' else 0.0
                net = money(gross + commission if r['action'] == '買' else gross - commission - tax)
                r.update(shares=shares, amount=net, gross_amount=gross, fee=commission, tax=tax)
                if r['action'] == '買':
                    cash = money(cash - net)
                    position = dict(type=r['type'], holding_days=0, date=target, price=price, shares=shares, cost=net, fee=commission, dividends=0.0, entry_cumulative_dividend=cumulative)
                else:
                    cash = money(cash + net)
                    r.update(gross_pnl=money((price-position['price'])*shares), pnl=money(net-position['cost']), total_pnl=money(net-position['cost']+position['dividends']), buy_date=position['date'], buy_price=position['price'], buy_fee=position['fee'])
                    realized = money(realized + r['pnl'])
                    closed.append(r)
                    position = None
                fills.append(r)
            session['decision'] = dict(side=r['action'], reason=r['reason'], price=r['price'])
            r['basis']['decision'] = copy.deepcopy(session['decision'])
            if r['action'] == '觀望' and analysis['side'] in ('買', '賣'):
                r.update(action='取消', side=analysis['side'])
            if r['action'] in ('買', '賣', '配息', '取消'):
                records.append(r)
            mark = day['close'] if day else bars[target]['close'] if target in bars else previous['close']
            market = money(position['shares'] * mark) if position else 0.0
            history.append(dict(date=target, cash=cash, market_value=market, assets=money(cash+market), realized_pnl=realized, unrealized_pnl=money(market-position['cost']) if position else 0.0, dividends=dividends_total))
        if day:
            prev = previous or day
            analyses[target] = close_analysis(day, prev, position)
            if target >= START:
                signals.append(copy.deepcopy(analyses[target]))
            previous = day
    if not history:
        history.append(initial_equity())
    last = history[-1]
    mark = by_date[last['date']]['close'] if last['date'] in by_date else bars[last['date']]['close'] if last['date'] in bars else days[-1]['close']
    gross_pnl = money(sum(r['gross_pnl'] for r in closed) + ((mark-position['price'])*position['shares'] if position else 0))
    summary = dict(last, gross_pnl=gross_pnl, initial_cash=INITIAL_CASH, total_pnl=money(last['assets']-INITIAL_CASH), return_pct=(last['assets']/INITIAL_CASH-1)*100, closed_trades=len(closed), trade_count=sum(r['action'] in ('買','賣') for r in fills), win_rate=sum(r['total_pnl']>0 for r in closed)/len(closed)*100 if closed else None)
    latest = days[-1]
    target = max(next_weekday(latest['date']), next_weekday((date.fromisoformat(START) - timedelta(days=1)).isoformat()))
    # 開盤後但收盤前，以今日交易日的三段流程顯示；收盤後切換到下一日。
    if sessions and sessions[-1]['date'] > latest['date']:
        target = sessions[-1]['date']
    analysis = analyses[latest['date']]
    pre_ready = now >= datetime.fromisoformat(target+'T08:45:00').replace(tzinfo=TZ)
    pre = premarket(overnight, target, analysis) if pre_ready else dict(date=target, ready=False, score=None, reason='開盤前待更新')
    session = next((x for x in reversed(sessions) if x['date'] == target), None)
    decision = session['decision'] if session else dict(side='待決定', reason='09:30 待決定', price=None)
    timeline = dict(close=analysis, premarket=pre, decision=decision, target_date=target, active='open' if session else 'premarket' if pre_ready else 'close')
    return dict(start=START, as_of=latest['date'], valuation_date=last['date'], source=payload['source'], warnings=payload.get('warnings', []), daily=days, signals=signals, records=records, fills=fills, position=position, summary=summary, equity=history, sessions=sessions, timeline=timeline, stage=stage)


def main():
    parser = argparse.ArgumentParser(description='0056 三段模擬交易')
    parser.add_argument('--stage', choices=['close', 'premarket', 'open', 'all'], default='all')
    parser.add_argument('--render-only', action='store_true', help='使用既有 state.json 重新產頁，不更新行情或計算結果')
    args = parser.parse_args()
    from panel import write_panel
    if args.render_only:
        # 純版面修改沿用既有結果，避免重新抓行情改變交易與收益。
        state = json.loads((ROOT / 'data' / 'state.json').read_text(encoding='utf-8'))
        template = (ROOT / 'page.html').read_text(encoding='utf-8')
        embedded = json.dumps(state, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
        panel = write_panel(state, read_cache('prices', {}), read_cache('intraday_0056', {}), read_cache('overnight', {}))
        (ROOT / 'index.html').write_text(template.replace('__STATE__', embedded).replace('__PANEL__', panel), encoding='utf-8')
        print('已使用既有資料重新產生 index.html；交易與收益不變。')
        return
    now = datetime.now(TZ)
    # 各階段均更新已收盤日線與當日配息事件，避免除息日早上漏調整停損。
    payload = load_prices(now)
    intraday, overnight, warnings = load_auxiliary(args.stage, now)
    payload['warnings'] = list(dict.fromkeys(payload.get('warnings', []) + warnings))
    state = simulate(payload, intraday, overnight, now, args.stage)
    template = (ROOT / 'page.html').read_text(encoding='utf-8')
    embedded = json.dumps(state, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    panel = write_panel(state, payload, intraday, overnight, now)
    html = template.replace('__STATE__', embedded).replace('__PANEL__', panel)
    (ROOT / 'data').mkdir(exist_ok=True)
    for name, value in [('prices', payload), ('intraday_0056', intraday), ('overnight', overnight), ('state', state)]:
        (ROOT / 'data' / f'{name}.json').write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    (ROOT / 'index.html').write_text(html, encoding='utf-8')
    print(f"0056｜{state['start']}～{state['as_of']}｜{payload['source']}")
    for row in state['records'][-5:]:
        print(f"{row['date']} {row['action']}{row.get('side', '')} {row['price'] if row['price'] is not None else '開盤／待定'}元 {row['shares']:,}股 金額={row['amount']} 損益={row['pnl']}")
    s = state['summary']
    print(f"成交{s['trade_count']}筆／完成{s['closed_trades']}趟｜現金{s['cash']:,.2f}｜已實現{s['realized_pnl']:+,.2f}｜未實現{s['unrealized_pnl']:+,.2f}｜配息{s['dividends']:,.2f}｜資產{s['assets']:,.2f}｜報酬{s['return_pct']:+.2f}%")


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'更新失敗：{type(error).__name__}：{error}', file=sys.stderr)
        sys.exit(1)
