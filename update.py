"""Fetch fixtures, odds and results, compute picks, write data.json."""
import csv, io, json, math, os, re, sys, time, unicodedata, difflib
import datetime as dt
import urllib.request

API = 'https://v3.football.api-sports.io'
CSV = 'https://www.football-data.co.uk/'
# API league id -> statistics file code
CODES = {39:'E0',40:'E1',41:'E2',42:'E3',43:'EC',179:'SC0',180:'SC1',183:'SC2',184:'SC3',78:'D1',79:'D2',
         135:'I1',136:'I2',140:'SP1',141:'SP2',61:'F1',62:'F2',88:'N1',144:'B1',94:'P1',203:'T1',197:'G1'}
ALIAS = {'manchester united':'man united','manchester city':'man city','nottingham forest':'nottm forest',
         'sheffield utd':'sheffield united','sheffield wednesday':'sheffield weds','west brom':'west brom',
         'atletico madrid':'ath madrid','athletic club':'ath bilbao','real sociedad':'sociedad','real betis':'betis',
         'espanyol':'espanol','rayo vallecano':'vallecano','celta vigo':'celta','borussia monchengladbach':'mgladbach',
         'eintracht frankfurt':'ein frankfurt','bayer leverkusen':'leverkusen','1 fc koln':'fc koln',
         'paris saint germain':'paris sg','saint etienne':'st etienne','inter milan':'inter','ac milan':'milan',
         'sporting cp':'sp lisbon','sc braga':'sp braga','peterborough':'peterboro','milton keynes dons':'mk dons'}
MIX = {'g':.5, 't':.3, 's':.1, 'c':.1}
COLS = {'g':('FTHG','FTAG'), 't':('HST','AST'), 's':('HS','AS'), 'c':('HC','AC')}
HALF_LIFE = 90
RULES = 2
MIN_ODD = 1.30
MIN_PROB = .50
HOME_LEAN = .06
FORM_LEAN = .06
DAILY_ODDS_CALLS = 12   # per run; the free plan allows 100 requests a day

def get(url, headers=None):
    req = urllib.request.Request(url, headers={'User-Agent':'picks-updater', **(headers or {})})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read()

def api(path):
    time.sleep(6.5)     # free plan: 10 requests a minute
    j = json.loads(get(API + path, {'x-apisports-key': os.environ['API_KEY']}))
    if j.get('errors'):
        raise RuntimeError(f"{path}: {j['errors']}")
    return j['response']

def table(path):
    try:
        text = get(CSV + path).decode('utf-8-sig', 'replace')
        return list(csv.DictReader(io.StringIO(text)))
    except Exception as e:
        print('csv skipped', path, e)
        return []

def parse_date(s):
    return dt.datetime.strptime(s, '%d/%m/%Y' if len(s) == 10 else '%d/%m/%y').date()

def history(code, today):
    y = today.year if today.month >= 7 else today.year - 1
    rows = []
    for start in (y - 1, y):
        season = f'{start % 100:02d}{(start + 1) % 100:02d}'
        rows += [r for r in table(f'mmz4281/{season}/{code}.csv') if r.get('FTHG') and r.get('Date')]
    for r in rows:
        r['d'] = parse_date(r['Date'])
    return sorted(rows, key=lambda r: r['d'])

def norm(s):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    return ' '.join(re.sub(r'[^a-z0-9 ]', ' ', s.replace("'", '')).split())

def find_team(name, names):
    """Match a fixture team name to a statistics name. No sure match -> None (no pick)."""
    by = {norm(n): n for n in names}
    k = norm(name)
    for c in (k, ALIAS.get(k)):
        if c in by:
            return by[c]
    words = set(k.split())
    part = [n for c, n in by.items() if set(c.split()) <= words]
    if len(part) == 1:
        return part[0]
    close = difflib.get_close_matches(k, list(by), 1, 0.88)
    return by[close[0]] if close else None

def num(r, c):
    try: return float(r[c])
    except (KeyError, ValueError, TypeError): return None

def model(rows, h, a, date):
    W = [(x, 0.5 ** ((date - x['d']).days / HALF_LIFE)) for x in rows if x['d'] < date]
    lh = la = used = 0
    base_goals = None
    for key, share in MIX.items():
        H, V = COLS[key]
        data = [(x, w) for x, w in W if num(x, H) is not None and num(x, V) is not None]
        total = sum(w for _, w in data)
        if not total: continue
        mh = sum(w * num(x, H) for x, w in data) / total
        ma = sum(w * num(x, V) for x, w in data) / total
        def strength(team, side, col, base):
            g = [(x, w) for x, w in data if x[side] == team]
            return (sum(w * num(x, col) for x, w in g) + 5 * base) / (sum(w for _, w in g) + 5) / base
        lh += share * strength(h, 'HomeTeam', H, mh) * strength(a, 'AwayTeam', H, mh)
        la += share * strength(a, 'AwayTeam', V, ma) * strength(h, 'HomeTeam', V, ma)
        used += share
        if key == 'g': base_goals = (mh, ma)
    if not base_goals: return None
    l, m = base_goals[0] * lh / used, base_goals[1] * la / used
    P = lambda k, x: math.exp(-x) * x ** k / math.factorial(k)
    g = {(i, j): P(i, l) * P(j, m) for i in range(11) for j in range(11)}
    s = sum(g.values())
    f = lambda cond: sum(v for (i, j), v in g.items() if cond(i, j)) / s
    return f(lambda i, j: i > j), f(lambda i, j: i == j), f(lambda i, j: i < j), f(lambda i, j: i + j > 1), f(lambda i, j: i + j > 2)

def probabilities(p):
    h, d, a, _, over25 = p
    return {'1':h, '2':a, '1X':h+d, 'X2':a+d, 'Over 1.5':p[3], 'Over 2.5':over25, 'Under 2.5':1-over25}

def home_form(rows, team, date):
    """Share of points the home side took from its last 5 home matches (0..1)."""
    g = [x for x in rows if x['HomeTeam'] == team and x['d'] < date][-5:]
    if not g: return 0
    pts = sum(3 if int(x['FTHG']) > int(x['FTAG']) else 1 if int(x['FTHG']) == int(x['FTAG']) else 0 for x in g)
    return pts / (3 * len(g))

def choose(p, mk, form):
    """One pick per match: decent price, likely enough, with a lean to the home side."""
    best = None
    for key, prob in probabilities(p).items():
        odd = price(mk, key)
        if not odd or odd < MIN_ODD or prob < MIN_PROB: continue
        score = prob
        if key in ('1', '1X'):
            score += HOME_LEAN + (FORM_LEAN if form >= .6 else 0)
        if not best or score > best[0]:
            best = (score, key, odd, prob)
    return best and best[1:]

def team_stats(rows, team):
    games = [x for x in rows if team in (x['HomeTeam'], x['AwayTeam'])][-10:]
    if len(games) < 5: return None
    out = [len(games)]
    for home_col, away_col in (('FTHG','FTAG'), ('FTAG','FTHG'), ('HS','AS'), ('HST','AST'), ('HC','AC')):
        v = [num(x, home_col if x['HomeTeam'] == team else away_col) for x in games]
        v = [i for i in v if i is not None]
        out.append(round(sum(v) / len(v), 1) if v else 0)
    return out

def markets_from_api(resp, h, a):
    if not resp or not resp[0].get('bookmakers'): return None
    bets = {b['id']: {str(v['value']): float(v['odd']) for v in b['values']} for b in resp[0]['bookmakers'][0]['bets']}
    mk = []
    def add(title, bet, items):
        got = [[short, label, bets[bet][val]] for val, short, label in items if val in bets.get(bet, {})]
        if got: mk.append([title, got])
    add('Result', 1, [('Home','1',f'{h} to win'), ('Draw','X','Draw'), ('Away','2',f'{a} to win')])
    add('Double chance', 12, [('Home/Draw','1X',f'{h} or draw'), ('Home/Away','12','No draw'), ('Draw/Away','X2',f'{a} or draw')])
    for n in ('1.5','2.5','3.5'):
        add(f'Goals {n}', 5, [(f'Over {n}',f'Over {n}',f'Over {n} goals'), (f'Under {n}',f'Under {n}',f'Under {n} goals')])
    add('Both teams to score', 8, [('Yes','Yes','Both teams to score'), ('No','No','Not both teams to score')])
    return mk or None

def markets_from_file(row, h, a):
    """1X2 odds from the fixtures file; double chance is worked out from them."""
    o = [num(row, c) for c in ('B365H','B365D','B365A')]
    if not all(o): return None
    dc = lambda x, y: round(1 / (1 / x + 1 / y), 2)
    goals = [[k, f'{k} goals', num(row, c)] for k, c in (('Over 2.5','B365>2.5'), ('Under 2.5','B365<2.5')) if num(row, c)]
    mk = [['Result', [['1',f'{h} to win',o[0]], ['X','Draw',o[1]], ['2',f'{a} to win',o[2]]]],
            ['Double chance', [['1X',f'{h} or draw',dc(o[0],o[1])], ['12','No draw',dc(o[0],o[2])], ['X2',f'{a} or draw',dc(o[1],o[2])]]]]
    return mk + ([['Goals 2.5', goals]] if goals else [])

def price(mk, key):
    for _, items in mk or []:
        for short, _, odd in items:
            if short == key: return odd
    return None

def result(key, i, j):
    return {'1':i > j, '2':j > i, '1X':i >= j, 'X2':j >= i, 'Over 1.5':i + j > 1, 'Over 2.5':i + j > 2, 'Under 2.5':i + j < 3}[key]

def main():
    now = dt.datetime.now(dt.timezone.utc)
    today = now.date()
    try:
        old = json.load(open('data.json', encoding='utf-8'))
    except (OSError, ValueError):
        old = {}
    M = {str(m['id']): m for m in old.get('matches', [])}
    record = old.get('record', {'won':0, 'lost':0})

    for offset in (-1, 0, 1):
        for f in api(f'/fixtures?date={today + dt.timedelta(offset)}&timezone=UTC'):
            fx, lg, t = f['fixture'], f['league'], f['teams']
            m = M.setdefault(str(fx['id']), {'id':fx['id'], 'r':None, 'x':None, 'mk':None, 'st':'wait'})
            m.update(h=t['home']['name'], a=t['away']['name'], hl=t['home'].get('logo'), al=t['away'].get('logo'),
                     lg=f"{lg['name']} ({lg['country']})", lid=lg['id'], t=fx['date'], status=fx['status']['short'])
            full = f['score']['fulltime']
            if m['status'] in ('FT','AET','PEN') and full['home'] is not None:
                m['score'] = [full['home'], full['away']]
                if m['r'] and m['st'] == 'wait':
                    m['st'] = 'hit' if result(m['r'][0], *m['score']) else 'miss'
                    record['won' if m['st'] == 'hit' else 'lost'] += 1

    start = lambda m: dt.datetime.fromisoformat(m['t'])
    upcoming = sorted((m for m in M.values() if m['status'] == 'NS' and start(m) > now and m['lid'] in CODES), key=start)
    files = {c: history(c, today) for c in sorted({CODES[m['lid']] for m in upcoming})}
    fixtures = table('fixtures.csv')

    calls = 0
    # matches that still have no odds first, then refresh the nearest ones to follow movement
    for m in sorted(upcoming, key=lambda m: (bool(m.get('live_odds')), start(m))):
        rows = files[CODES[m['lid']]]
        names = {r['HomeTeam'] for r in rows} | {r['AwayTeam'] for r in rows}
        h, a = find_team(m['h'], names), find_team(m['a'], names)
        if not h or not a:
            print('no statistics match:', m['lg'], m['h'], '-', m['a'])
            continue
        sh, sa = team_stats(rows, h), team_stats(rows, a)
        if not sh or not sa: continue
        m['x'] = [sh, sa]
        mk = None
        if calls < DAILY_ODDS_CALLS:
            calls += 1
            try:
                mk = markets_from_api(api(f"/odds?fixture={m['id']}"), m['h'], m['a'])
            except Exception as e:
                print('odds skipped', m['id'], e)
        if mk:
            m['mk'], m['live_odds'] = mk, True
        elif not m.get('live_odds'):
            row = next((r for r in fixtures if r.get('HomeTeam') == h and r.get('AwayTeam') == a), None)
            if row: m['mk'] = markets_from_file(row, m['h'], m['a'])
        if m.get('v') != RULES:     # rules changed: redo picks for matches not started yet
            m['r'] = None
        if m['r'] is None:           # a pick is locked once published and never edited
            p = model(rows, h, a, start(m).date())
            if not p: continue
            got = choose(p, m['mk'], home_form(rows, h, start(m).date()))
            if got:
                key, odd, conf = got
                m['r'], m['v'] = [key, odd, round(conf * 100)], RULES
                m['approx'] = not m.get('live_odds') and key in ('1X','X2')
        if m['r']:
            m['now'] = price(m['mk'], m['r'][0])

    keep = today - dt.timedelta(1)
    out = [m for m in M.values() if start(m).date() >= keep]
    with open('data.json', 'w', encoding='utf-8') as f:
        json.dump({'updated':now.isoformat(timespec='minutes'), 'record':record, 'matches':out}, f, ensure_ascii=False, separators=(',',':'))
    print(len(out), 'matches,', sum(1 for m in out if m['r']), 'picks')

if __name__ == '__main__':
    main()
