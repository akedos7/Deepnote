"""
iddaa_markets.py  -  iddaa bultenindeki pazarlarin olasiliklari + mac sonu sonuclandirma

compute(...)  : PRO motorun skor matrisi (Dixon-Coles/Elo), yari dagilimi ve korner/kart
                Negatif Binom dagilimlarindan iddaa pazarlarini hesaplar.
settle(id, r) : Mac sonucu (skor, ilk yari, korner, kart) ile pazar tuttu mu?
                True / False / None (veri yok ya da olay sirasi gerekir -> puanlanamaz).

Hesaplanamayan (veri yok) pazarlar bilerek eklenmedi: gol nasil atilir (sut/kafa/penalti),
oyuncu bazli pazarlar, tac/kale vurusu.
v2 (18.12.2026): kac farkla kazanir, yari kazanir, her iki yari pazarlari, MS+Alt/Ust 4.5, gol dakika araligi,
korner handikap, 1. yari sari kart, karsilasma kombo (gol+korner+kart), takim sut / isabetli sut / faul.
YENI PAZARLAR HEP LISTENIN SONUNA EKLENIR: panel olasilik vektorleri katalog sirasina bagli.
Yari korner pazarlari ilk yari korner payini %46 kabul eder (football-data'da ilk yari
korner verisi yok); bunlar "yaklasik" isaretlidir ve karnede puanlanamaz.
"""
import math

GOAL_LINES = (0.5, 1.5, 2.5, 3.5, 4.5, 5.5)
TEAM_LINES = (0.5, 1.5, 2.5, 3.5)
HT_LINES = (0.5, 1.5, 2.5)
HT_TEAM_LINES = (0.5, 1.5)
CORNER_LINES = (7.5, 8.5, 9.5, 10.5, 11.5, 12.5)
CORNER_TEAM_LINES = (2.5, 3.5, 4.5, 5.5, 6.5)
HT_CORNER_LINES = (3.5, 4.5, 5.5)
YELLOW_LINES = (2.5, 3.5, 4.5, 5.5, 6.5)
YELLOW_TEAM_LINES = (0.5, 1.5, 2.5)
GOAL_MINUTES = (5, 10, 15, 20, 25, 30)
CORNER_HCP = (0.5, 1.5, 2.5, 3.5)
H1_YELLOW_LINES = (0.5, 1.5, 2.5)
H1_YELLOW_SHARE = 0.40          # sari kartlarin yaklasik %40'i ilk yarida (2. yari daha sert)
SHOT_LINES = (20.5, 22.5, 24.5, 26.5, 28.5, 30.5)
SHOT_TEAM_LINES = (8.5, 10.5, 12.5, 14.5, 16.5)
SOT_LINES = (6.5, 7.5, 8.5, 9.5, 10.5, 11.5)
SOT_TEAM_LINES = (2.5, 3.5, 4.5, 5.5)
FOUL_LINES = (20.5, 22.5, 24.5, 26.5, 28.5)
FOUL_TEAM_LINES = (9.5, 11.5, 13.5, 15.5)
HT_CORNER_SHARE = 0.46
MAXG = 10


# ------------------------------------------------------------------ dagilimlar
def pois(k, lam):
    return math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1)) if lam > 0 else (1.0 if k == 0 else 0.0)


def nb_pmf(mu, r, n):
    """Negatif Binom (ortalama mu, sekil r); r buyukse Poisson'a yaklasir."""
    if mu <= 0:
        return [1.0] + [0.0] * (n - 1)
    if not r or r > 1e5:
        return [pois(k, mu) for k in range(n)]
    p = r / (r + mu)
    out = [math.exp(math.lgamma(k + r) - math.lgamma(r) - math.lgamma(k + 1) + r * math.log(p) + k * math.log(1 - p))
           for k in range(n)]
    s = sum(out)
    return [x / s for x in out]


def conv(a, b):
    out = [0.0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        if x:
            for j, y in enumerate(b):
                out[i + j] += x * y
    return out


def half_matrix(lh, la, n=8):
    ph, pa = [pois(i, lh) for i in range(n)], [pois(j, la) for j in range(n)]
    return [[ph[i] * pa[j] for j in range(n)] for i in range(n)]


# ------------------------------------------------------------------ hesaplama
def _goal_share(t, ht_ratio):
    """Gollerin ilk t dakikadaki payi (ilk yarida dogrusal yaklasim; 45. dk = ilk yari payi)."""
    return ht_ratio * min(t, 45) / 45.0


def compute(M, ht_ratio=0.44, corners=None, yellow=None, red=None, shots=None, sot=None, fouls=None):
    """
    M        : tam mac skor matrisi (liste/numpy), M[i][j] = P(ev i, dep j)
    shots / sot / fouls : (ev_ort, dep_ort, r) | None  (takim sut, isabetli sut, faul)
    ht_ratio : gollerin ilk yari payi
    corners  : (ev_ort, dep_ort, r) | None      yellow: (ev_ort, dep_ort, r) | None
    red      : (ev_kirmizi_ort, dep_kirmizi_ort) | None
    Doner: [{"g": grup, "n": ad, "p": olasilik, "id": sonuclandirma_kodu}]
    """
    M = [list(map(float, row)) for row in M]
    n = len(M)
    tot = sum(map(sum, M))
    M = [[x / tot for x in row] for row in M]
    lh = sum(i * M[i][j] for i in range(n) for j in range(n))
    la = sum(j * M[i][j] for i in range(n) for j in range(n))
    out = []
    add = lambda g, nm, p, i: out.append({"g": g, "n": nm, "p": round(max(0.0, min(1.0, p)), 4), "id": i})
    S = lambda f: sum(M[i][j] for i in range(n) for j in range(n) if f(i, j))

    p1, px, p2 = S(lambda i, j: i > j), S(lambda i, j: i == j), S(lambda i, j: i < j)
    for nm, p, i in (("1", p1, "MS_1"), ("0", px, "MS_X"), ("2", p2, "MS_2")):
        add("Maç Sonucu", nm, p, i)
    for nm, p, i in (("1 ve 0", p1 + px, "CS_1X"), ("1 ve 2", p1 + p2, "CS_12"), ("0 ve 2", px + p2, "CS_X2")):
        add("Çifte Şans", nm, p, i)
    for h in (1, 2, 3):          # (0:h) deplasmana +h ; (h:0) ev sahibine +h
        for side, sgn, lab in (("A", 1, f"0:{h}"), ("H", -1, f"{h}:0")):
            for res, nm in (("1", "1"), ("X", "0"), ("2", "2")):
                f = {"1": lambda i, j, h=h, s=sgn: (i - j) - s * h > 0,
                     "X": lambda i, j, h=h, s=sgn: (i - j) - s * h == 0,
                     "2": lambda i, j, h=h, s=sgn: (i - j) - s * h < 0}[res]
                add(f"Handikaplı Maç Sonucu ({lab})", nm, S(f), f"HCP_{side}{h}_{res}")
    for ln in GOAL_LINES:
        o = S(lambda i, j, ln=ln: i + j > ln)
        add("Alt/Üst", f"Üst {ln}", o, f"OU_{ln}_O"); add("Alt/Üst", f"Alt {ln}", 1 - o, f"OU_{ln}_U")
    for side, lab, f in (("H", "Ev Sahibi", lambda i, j: i), ("A", "Deplasman", lambda i, j: j)):
        for ln in TEAM_LINES:
            o = S(lambda i, j, ln=ln, f=f: f(i, j) > ln)
            add(f"{lab} Alt/Üst", f"Üst {ln}", o, f"T{side}_{ln}_O"); add(f"{lab} Alt/Üst", f"Alt {ln}", 1 - o, f"T{side}_{ln}_U")
    for lo, hi, nm in ((0, 1, "0-1"), (2, 3, "2-3"), (4, 5, "4-5"), (6, 99, "6+")):
        add("Toplam Gol Aralığı", nm, S(lambda i, j, lo=lo, hi=hi: lo <= i + j <= hi), f"TG_{lo}_{hi}")
    bt = S(lambda i, j: i > 0 and j > 0)
    add("Karşılıklı Gol", "Var", bt, "KG_Y"); add("Karşılıklı Gol", "Yok", 1 - bt, "KG_N")
    odd = S(lambda i, j: (i + j) % 2 == 1)
    add("Tek / Çift", "Tek", odd, "TC_T"); add("Tek / Çift", "Çift", 1 - odd, "TC_C")
    for r, nm, f in (("1", "1", lambda i, j: i > j), ("X", "0", lambda i, j: i == j), ("2", "2", lambda i, j: i < j)):
        for kg, kn, g in (("Y", "Var", lambda i, j: i > 0 and j > 0), ("N", "Yok", lambda i, j: i == 0 or j == 0)):
            add("Maç Sonucu ve Karşılıklı Gol", f"{nm} ve {kn}", S(lambda i, j, f=f, g=g: f(i, j) and g(i, j)), f"MSKG_{r}_{kg}")
        for ln in (1.5, 2.5, 3.5):
            for ou, on, g in (("O", "Üst", lambda i, j, ln=ln: i + j > ln), ("U", "Alt", lambda i, j, ln=ln: i + j < ln)):
                add(f"Maç Sonucu ve Alt/Üst {ln}", f"{nm} ve {on}", S(lambda i, j, f=f, g=g: f(i, j) and g(i, j)),
                    f"MSOU_{r}_{ln}_{ou}")
    for kg, kn in (("Y", "Var"), ("N", "Yok")):
        for ou, on in (("O", "Üst"), ("U", "Alt")):
            add("Karşılıklı Gol ve Alt/Üst 2.5", f"KG {kn} ve {on}",
                S(lambda i, j, kg=kg, ou=ou: ((i > 0 and j > 0) == (kg == "Y")) and ((i + j > 2.5) == (ou == "O"))),
                f"KGOU_{kg}_{ou}")
    for i in range(5):
        for j in range(5):
            add("Maç Skoru", f"{i}:{j}", M[i][j] if i < n and j < n else 0.0, f"SC_{i}_{j}")
    add("Maç Skoru", "diğer", S(lambda i, j: i > 4 or j > 4), "SC_OTHER")
    # ilk golu kim atar (Poisson sureci varsayimi; olay sirasi verisi yok -> karnede puanlanmaz)
    lt = lh + la
    pg = 1 - math.exp(-lt)
    add("İlk Golü Kim Atar", "1", pg * lh / lt if lt else 0, "FG_1")
    add("İlk Golü Kim Atar", "Olmaz", 1 - pg, "FG_0")
    add("İlk Golü Kim Atar", "2", pg * la / lt if lt else 0, "FG_2")

    # --- yarilar (bagimsiz yari Poisson; PRO motorla ayni yaklasim)
    H1 = half_matrix(lh * ht_ratio, la * ht_ratio)
    H2 = half_matrix(lh * (1 - ht_ratio), la * (1 - ht_ratio))
    hn = len(H1)
    S1 = lambda f: sum(H1[i][j] for i in range(hn) for j in range(hn) if f(i, j))
    S2 = lambda f: sum(H2[i][j] for i in range(hn) for j in range(hn) if f(i, j))
    for half, SS, pre, lab in ((1, S1, "H1", "1. Yarı"), (2, S2, "H2", "2. Yarı")):
        a, d, b = SS(lambda i, j: i > j), SS(lambda i, j: i == j), SS(lambda i, j: i < j)
        add(f"{lab} Sonucu", "1", a, f"{pre}_1"); add(f"{lab} Sonucu", "0", d, f"{pre}_X"); add(f"{lab} Sonucu", "2", b, f"{pre}_2")
        k = SS(lambda i, j: i > 0 and j > 0)
        add(f"{lab} Karşılıklı Gol", "Var", k, f"{pre}KG_Y"); add(f"{lab} Karşılıklı Gol", "Yok", 1 - k, f"{pre}KG_N")
        for ln in HT_LINES:
            o = SS(lambda i, j, ln=ln: i + j > ln)
            add(f"{lab} Alt/Üst", f"Üst {ln}", o, f"{pre}OU_{ln}_O"); add(f"{lab} Alt/Üst", f"Alt {ln}", 1 - o, f"{pre}OU_{ln}_U")
        if half == 1:
            add("1. Yarı Çifte Şans", "1 ve 0", a + d, "H1CS_1X"); add("1. Yarı Çifte Şans", "1 ve 2", a + b, "H1CS_12")
            add("1. Yarı Çifte Şans", "0 ve 2", d + b, "H1CS_X2")
            for side, sl, f in (("H", "Ev Sahibi", lambda i, j: i), ("A", "Deplasman", lambda i, j: j)):
                for ln in HT_TEAM_LINES:
                    o = SS(lambda i, j, ln=ln, f=f: f(i, j) > ln)
                    add(f"{sl} 1. Yarı Alt/Üst", f"Üst {ln}", o, f"H1T{side}_{ln}_O")
                    add(f"{sl} 1. Yarı Alt/Üst", f"Alt {ln}", 1 - o, f"H1T{side}_{ln}_U")
            for i in range(3):
                for j in range(3):
                    add("1. Yarı Skoru", f"{i}:{j}", H1[i][j], f"H1SC_{i}_{j}")
            add("1. Yarı Skoru", "diğer", S1(lambda i, j: i > 2 or j > 2), "H1SC_OTHER")
            for r, nm, f in (("1", "1", lambda i, j: i > j), ("X", "0", lambda i, j: i == j), ("2", "2", lambda i, j: i < j)):
                for kg, kn, g in (("Y", "Var", lambda i, j: i > 0 and j > 0), ("N", "Yok", lambda i, j: i == 0 or j == 0)):
                    add("1. Yarı Sonucu ve 1. Yarı Karşılıklı Gol", f"{nm} ve {kn}", SS(lambda i, j, f=f, g=g: f(i, j) and g(i, j)),
                        f"H1MSKG_{r}_{kg}")
                for ou, on, g in (("O", "Üst", lambda i, j: i + j > 1.5), ("U", "Alt", lambda i, j: i + j < 1.5)):
                    add("1. Yarı Sonucu ve 1. Yarı Alt/Üst 1.5", f"{nm} ve {on}", SS(lambda i, j, f=f, g=g: f(i, j) and g(i, j)),
                        f"H1MSOU_{r}_{ou}")
    # IY/MS ve hangi yarida daha cok gol
    htft = {}
    more = {"1": 0.0, "E": 0.0, "2": 0.0}
    for i1 in range(hn):
        for j1 in range(hn):
            p_1 = H1[i1][j1]
            r1 = "1" if i1 > j1 else ("X" if i1 == j1 else "2")
            for i2 in range(hn):
                for j2 in range(hn):
                    p = p_1 * H2[i2][j2]
                    fi, fj = i1 + i2, j1 + j2
                    r2 = "1" if fi > fj else ("X" if fi == fj else "2")
                    htft[(r1, r2)] = htft.get((r1, r2), 0.0) + p
                    g1, g2 = i1 + j1, i2 + j2
                    more["1" if g1 > g2 else ("E" if g1 == g2 else "2")] += p
    lab = {"1": "1", "X": "0", "2": "2"}
    for (r1, r2), p in sorted(htft.items()):
        add("İlk Yarı / Maç Sonucu", f"{lab[r1]}/{lab[r2]}", p, f"HTFT_{r1}_{r2}")
    add("Hangi Yarıda Daha Fazla Gol Olur", "1.", more["1"], "MORE_1")
    add("Hangi Yarıda Daha Fazla Gol Olur", "Eşit", more["E"], "MORE_E")
    add("Hangi Yarıda Daha Fazla Gol Olur", "2.", more["2"], "MORE_2")

    # --- korner
    if corners:
        ch, ca, r = corners
        ph, pa = nb_pmf(ch, r, 26), nb_pmf(ca, r, 26)
        pt = conv(ph, pa)
        over = lambda dist, ln: sum(p for k, p in enumerate(dist) if k > ln)
        for ln in CORNER_LINES:
            o = over(pt, ln)
            add("Korner Sayısı Alt/Üst", f"Üst {ln}", o, f"CO_{ln}_O"); add("Korner Sayısı Alt/Üst", f"Alt {ln}", 1 - o, f"CO_{ln}_U")
        for lo, hi, nm in ((0, 8, "0-8"), (9, 11, "9-11"), (12, 99, "12+")):
            add("Toplam Korner Aralığı", nm, sum(p for k, p in enumerate(pt) if lo <= k <= hi), f"CR_{lo}_{hi}")
        co = sum(p for k, p in enumerate(pt) if k % 2 == 1)
        add("Korner Tek/Çift", "Tek", co, "CTC_T"); add("Korner Tek/Çift", "Çift", 1 - co, "CTC_C")
        m1 = sum(ph[i] * pa[j] for i in range(len(ph)) for j in range(len(pa)) if i > j)
        m0 = sum(ph[i] * pa[i] for i in range(min(len(ph), len(pa))))
        add("Hangi Takım Daha Çok Korner Kullanır", "1", m1, "CM_1")
        add("Hangi Takım Daha Çok Korner Kullanır", "0", m0, "CM_X")
        add("Hangi Takım Daha Çok Korner Kullanır", "2", 1 - m1 - m0, "CM_2")
        for side, sl, dist in (("H", "Ev Sahibi", ph), ("A", "Deplasman", pa)):
            for ln in CORNER_TEAM_LINES:
                o = over(dist, ln)
                add(f"{sl} Toplam Korner Alt/Üst", f"Üst {ln}", o, f"C{side}_{ln}_O")
                add(f"{sl} Toplam Korner Alt/Üst", f"Alt {ln}", 1 - o, f"C{side}_{ln}_U")
        # n'inci korneri kim kullanir (her korner bagimsiz, ev payi = ch/(ch+ca)); olay sirasi -> puanlanmaz
        share = ch / (ch + ca) if ch + ca else 0.5
        for nth in (1, 3, 5):
            ge = over(pt, nth - 1)
            add(f"{nth}. Korneri Hangi Takım Kullanır", "1", ge * share, f"CN{nth}_1")
            add(f"{nth}. Korneri Hangi Takım Kullanır", "Olmaz", 1 - ge, f"CN{nth}_0")
            add(f"{nth}. Korneri Hangi Takım Kullanır", "2", ge * (1 - share), f"CN{nth}_2")
        # ilk yari korner (yaklasik)
        hph, hpa = nb_pmf(ch * HT_CORNER_SHARE, r, 16), nb_pmf(ca * HT_CORNER_SHARE, r, 16)
        hpt = conv(hph, hpa)
        for ln in HT_CORNER_LINES:
            o = over(hpt, ln)
            add("1. Yarı Toplam Korner Alt/Üst (yaklaşık)", f"Üst {ln}", o, f"H1CO_{ln}_O")
            add("1. Yarı Toplam Korner Alt/Üst (yaklaşık)", f"Alt {ln}", 1 - o, f"H1CO_{ln}_U")
        for lo, hi, nm in ((0, 4, "0-4"), (5, 6, "5-6"), (7, 99, "7+")):
            add("1. Yarı Toplam Korner Aralığı (yaklaşık)", nm, sum(p for k, p in enumerate(hpt) if lo <= k <= hi), f"H1CR_{lo}_{hi}")

    # --- kart
    if yellow:
        yh, ya, r = yellow
        ph, pa = nb_pmf(yh, r, 16), nb_pmf(ya, r, 16)
        pt = conv(ph, pa)
        over = lambda dist, ln: sum(p for k, p in enumerate(dist) if k > ln)
        for ln in YELLOW_LINES:
            o = over(pt, ln)
            add("Sarı Kart Alt/Üst", f"Üst {ln}", o, f"YO_{ln}_O"); add("Sarı Kart Alt/Üst", f"Alt {ln}", 1 - o, f"YO_{ln}_U")
        for side, sl, dist in (("H", "Ev Sahibi", ph), ("A", "Deplasman", pa)):
            for ln in YELLOW_TEAM_LINES:
                o = over(dist, ln)
                add(f"{sl} Sarı Kart Alt/Üst", f"Üst {ln}", o, f"Y{side}_{ln}_O")
                add(f"{sl} Sarı Kart Alt/Üst", f"Alt {ln}", 1 - o, f"Y{side}_{ln}_U")
        m1 = sum(ph[i] * pa[j] for i in range(len(ph)) for j in range(len(pa)) if i > j)
        m0 = sum(ph[i] * pa[i] for i in range(len(ph)))
        add("Hangi Takım Daha Çok Kart Görür", "1", m1, "YM_1"); add("Hangi Takım Daha Çok Kart Görür", "0", m0, "YM_X")
        add("Hangi Takım Daha Çok Kart Görür", "2", 1 - m1 - m0, "YM_2")
    if red:
        rh, ra = red
        add("Kırmızı Kart", "Var", 1 - math.exp(-(rh + ra)), "RED_Y"); add("Kırmızı Kart", "Yok", math.exp(-(rh + ra)), "RED_N")

    # ================= v2: yeni pazarlar (sira degismesin diye hep sonda) =================
    for code, nm, f in (("H3", "Ev 3+", lambda i, j: i - j >= 3), ("H2", "Ev 2", lambda i, j: i - j == 2),
                        ("H1", "Ev 1", lambda i, j: i - j == 1), ("X", "Beraberlik", lambda i, j: i == j),
                        ("A1", "Dep 1", lambda i, j: j - i == 1), ("A2", "Dep 2", lambda i, j: j - i == 2),
                        ("A3", "Dep 3+", lambda i, j: j - i >= 3)):
        add("Hangi Takım Kaç Farkla Kazanır", nm, S(f), f"MARG_{code}")
    for r_, nm, f in (("1", "1", lambda i, j: i > j), ("X", "0", lambda i, j: i == j), ("2", "2", lambda i, j: i < j)):
        for ou, on, g in (("O", "Üst", lambda i, j: i + j > 4.5), ("U", "Alt", lambda i, j: i + j < 4.5)):
            add("Maç Sonucu ve Alt/Üst 4.5", f"{nm} ve {on}", S(lambda i, j, f=f, g=g: f(i, j) and g(i, j)), f"MSOU_{r_}_4.5_{ou}")
    a1, a2 = S1(lambda i, j: i > j), S2(lambda i, j: i > j)
    b1, b2 = S1(lambda i, j: i < j), S2(lambda i, j: i < j)
    for side, lab, x1, x2 in (("H", "Ev Sahibi", a1, a2), ("A", "Deplasman", b1, b2)):
        y = 1 - (1 - x1) * (1 - x2)
        add(f"{lab} Yarı Kazanır", "Evet", y, f"WH{side}_Y"); add(f"{lab} Yarı Kazanır", "Hayır", 1 - y, f"WH{side}_N")
        y = x1 * x2
        add(f"{lab} Her İki Yarıyı Kazanır", "Evet", y, f"WB{side}_Y"); add(f"{lab} Her İki Yarıyı Kazanır", "Hayır", 1 - y, f"WB{side}_N")
    u1, u2 = S1(lambda i, j: i + j < 1.5), S2(lambda i, j: i + j < 1.5)
    add("Her İki Yarıda da Alt 1.5", "Evet", u1 * u2, "BHU_Y"); add("Her İki Yarıda da Alt 1.5", "Hayır", 1 - u1 * u2, "BHU_N")
    o1, o2 = 1 - u1, 1 - u2
    add("Her İki Yarıda da Üst 1.5", "Evet", o1 * o2, "BHO_Y"); add("Her İki Yarıda da Üst 1.5", "Hayır", 1 - o1 * o2, "BHO_N")
    k1, k2 = S1(lambda i, j: i > 0 and j > 0), S2(lambda i, j: i > 0 and j > 0)
    for c1, n1, q1 in (("Y", "Evet", k1), ("N", "Hayır", 1 - k1)):
        for c2, n2, q2 in (("Y", "Evet", k2), ("N", "Hayır", 1 - k2)):
            add("1. ve 2. Yarıda Karşılıklı Gol", f"{n1} / {n2}", q1 * q2, f"BKG_{c1}{c2}")
    for side, lab, f in (("H", "Ev Sahibi", lambda i, j: i), ("A", "Deplasman", lambda i, j: j)):
        g1, g2 = S1(lambda i, j, f=f: f(i, j) > 0), S2(lambda i, j, f=f: f(i, j) > 0)
        add(f"{lab} Her İki Yarıda da Gol Atar", "Evet", g1 * g2, f"SB{side}_Y")
        add(f"{lab} Her İki Yarıda da Gol Atar", "Hayır", 1 - g1 * g2, f"SB{side}_N")
        tm = {"1": 0.0, "E": 0.0, "2": 0.0}
        p1d = [sum(H1[i][j] for i in range(hn) for j in range(hn) if f(i, j) == k) for k in range(hn)]
        p2d = [sum(H2[i][j] for i in range(hn) for j in range(hn) if f(i, j) == k) for k in range(hn)]
        for x in range(hn):
            for y_ in range(hn):
                tm["1" if x > y_ else ("E" if x == y_ else "2")] += p1d[x] * p2d[y_]
        for k_, nm in (("1", "1."), ("E", "Eşit"), ("2", "2.")):
            add(f"{lab} Hangi Yarıda Daha Fazla Gol Atar", nm, tm[k_], f"TM{side}_{k_}")
    odd1 = S1(lambda i, j: (i + j) % 2 == 1)
    add("1. Yarı Tek/Çift", "Tek", odd1, "H1TC_T"); add("1. Yarı Tek/Çift", "Çift", 1 - odd1, "H1TC_C")
    for t_ in GOAL_MINUTES:
        q = 1 - math.exp(-(lh + la) * _goal_share(t_, ht_ratio))
        add("Gol Dakika Aralığı (yaklaşık)", f"0-{t_}. dk gol olur", q, f"GM_{t_}_Y")
        add("Gol Dakika Aralığı (yaklaşık)", f"0-{t_}. dk gol olmaz", 1 - q, f"GM_{t_}_N")
    over = lambda dist, ln: sum(p for k, p in enumerate(dist) if k > ln)
    atleast = lambda dist, k: sum(p for kk, p in enumerate(dist) if kk >= k)
    if corners:
        ch, ca, r = corners
        ph, pa = nb_pmf(ch, r, 26), nb_pmf(ca, r, 26)
        diff = {}
        for i, x in enumerate(ph):
            for j, y_ in enumerate(pa):
                diff[i - j] = diff.get(i - j, 0.0) + x * y_
        for h in CORNER_HCP:
            pa_ = sum(p for d, p in diff.items() if d - h > 0)        # (0:h) deplasmana +h
            add(f"Korner Handikap (0:{h})", "1", pa_, f"CHC_A{h}_1"); add(f"Korner Handikap (0:{h})", "2", 1 - pa_, f"CHC_A{h}_2")
            ph_ = sum(p for d, p in diff.items() if d + h > 0)        # (h:0) ev sahibine +h
            add(f"Korner Handikap ({h}:0)", "1", ph_, f"CHC_H{h}_1"); add(f"Korner Handikap ({h}:0)", "2", 1 - ph_, f"CHC_H{h}_2")
    if yellow:
        yh, ya, r = yellow
        hy1 = conv(nb_pmf(yh * H1_YELLOW_SHARE, r, 10), nb_pmf(ya * H1_YELLOW_SHARE, r, 10))
        for ln in H1_YELLOW_LINES:
            o = over(hy1, ln)
            add("1. Yarı Sarı Kart Alt/Üst (yaklaşık)", f"Üst {ln}", o, f"H1YO_{ln}_O")
            add("1. Yarı Sarı Kart Alt/Üst (yaklaşık)", f"Alt {ln}", 1 - o, f"H1YO_{ln}_U")
    # karsilasma kombo: gol + korner (+ kart); bilesenler bagimsiz kabul edilir (iliski olculmedi)
    if corners:
        ch, ca, r = corners
        gdist = [0.0] * (2 * n)
        for i in range(n):
            for j in range(n):
                gdist[i + j] += M[i][j]
        cdist = conv(nb_pmf(ch, r, 26), nb_pmf(ca, r, 26))
        ydist = conv(nb_pmf(yellow[0], yellow[2], 16), nb_pmf(yellow[1], yellow[2], 16)) if yellow else None
        for g in (2, 3, 4):
            for c in (9, 12):
                for k in ((0, 3, 4, 5) if ydist else (0,)):
                    q = atleast(gdist, g) * atleast(cdist, c) * (atleast(ydist, k) if k else 1.0)
                    nm = f"{g}+ gol, {c}+ korner" + (f", {k}+ kart" if k else "")
                    add("Karşılaşma Kombo (yaklaşık)", nm, q, f"KMB_{g}_{c}_{k}")
        for side, lab, gi, cmu in (("H", "Ev", 0, ch), ("A", "Dep", 1, ca)):
            tg = [sum(M[i][j] for i in range(n) for j in range(n) if (i if gi == 0 else j) == k) for k in range(n)]
            td = nb_pmf(cmu, r, 20)
            for g in (1, 2, 3):
                for c in (5, 6, 7):
                    add(f"{lab} Takım Kombo (yaklaşık)", f"{lab} {g}+ gol, {c}+ korner", atleast(tg, g) * atleast(td, c), f"KMT{side}_{g}_{c}")
    # takim istatistikleri
    for spec, grp, code, lines, tlines, nmax in ((shots, "Şut", "SH", SHOT_LINES, SHOT_TEAM_LINES, 60),
                                                (sot, "İsabetli Şut", "ST", SOT_LINES, SOT_TEAM_LINES, 30),
                                                (fouls, "Faul", "FL", FOUL_LINES, FOUL_TEAM_LINES, 60)):
        if not spec:
            continue
        mh, ma, r = spec
        ph, pa = nb_pmf(mh, r, nmax), nb_pmf(ma, r, nmax)
        pt = conv(ph, pa)
        for ln in lines:
            o = over(pt, ln)
            add(f"Toplam {grp} Alt/Üst", f"Üst {ln}", o, f"{code}T_{ln}_O"); add(f"Toplam {grp} Alt/Üst", f"Alt {ln}", 1 - o, f"{code}T_{ln}_U")
        for side, sl, dist in (("H", "Ev Sahibi", ph), ("A", "Deplasman", pa)):
            for ln in tlines:
                o = over(dist, ln)
                add(f"{sl} {grp} Alt/Üst", f"Üst {ln}", o, f"{code}{side}_{ln}_O")
                add(f"{sl} {grp} Alt/Üst", f"Alt {ln}", 1 - o, f"{code}{side}_{ln}_U")
        m1 = sum(ph[i] * pa[j] for i in range(len(ph)) for j in range(len(pa)) if i > j)
        m0 = sum(ph[i] * pa[i] for i in range(min(len(ph), len(pa))))
        add(f"Hangi Takım Daha Çok {grp}", "1", m1, f"{code}M_1"); add(f"Hangi Takım Daha Çok {grp}", "0", m0, f"{code}M_X")
        add(f"Hangi Takım Daha Çok {grp}", "2", 1 - m1 - m0, f"{code}M_2")
    return out


# ------------------------------------------------------------- sonuclandirma
def settle(mid, r):
    """r: {"hg","ag","hthg","htag","hc","ac","hy","ay","hr","ar", v2: "gm" gol dakikalari, "hy1","ay1" ilk yari sari,
        "hsh","ash" sut, "hst","ast" isabetli sut, "hf","af" faul} -> True/False/None"""
    if not r or r.get("hg") is None:
        return None
    hg, ag = int(r["hg"]), int(r["ag"])
    ht = (r.get("hthg"), r.get("htag"))
    has_ht = ht[0] is not None and ht[1] is not None
    h1h, h1a = (int(ht[0]), int(ht[1])) if has_ht else (None, None)
    t = mid.split("_")
    k = t[0]
    res = lambda a, b: "1" if a > b else ("X" if a == b else "2")
    ou = lambda v, ln, s: (v > float(ln)) if s == "O" else (v < float(ln))
    try:
        if k == "MS":
            return res(hg, ag) == t[1]
        if k == "CS":
            return res(hg, ag) in t[1]
        if k == "HCP":
            side, h = t[1][0], int(t[1][1:])
            d = (hg - ag) - (h if side == "A" else -h)
            return {"1": d > 0, "X": d == 0, "2": d < 0}[t[2]]
        if k == "OU":
            return ou(hg + ag, t[1], t[2])
        if k in ("TH", "TA"):
            return ou(hg if k == "TH" else ag, t[1], t[2])
        if k == "TG":
            return int(t[1]) <= hg + ag <= int(t[2])
        if k == "KG":
            return (hg > 0 and ag > 0) == (t[1] == "Y")
        if k == "TC":
            return ((hg + ag) % 2 == 1) == (t[1] == "T")
        if k == "MSKG":
            return res(hg, ag) == t[1] and ((hg > 0 and ag > 0) == (t[2] == "Y"))
        if k == "MSOU":
            return res(hg, ag) == t[1] and ou(hg + ag, t[2], t[3])
        if k == "KGOU":
            return ((hg > 0 and ag > 0) == (t[1] == "Y")) and ((hg + ag > 2.5) == (t[2] == "O"))
        if k == "SC":
            if t[1] == "OTHER":
                return hg > 4 or ag > 4
            return hg == int(t[1]) and ag == int(t[2])
        # ---- v2
        if k == "MARG":
            d = hg - ag
            return {"H3": d >= 3, "H2": d == 2, "H1": d == 1, "X": d == 0, "A1": d == -1, "A2": d == -2, "A3": d <= -3}[t[1]]
        if k in ("WHH", "WHA", "WBH", "WBA", "BHU", "BHO", "BKG", "SBH", "SBA", "TMH", "TMA", "H1TC"):
            if not has_ht:
                return None
            h2h, h2a = hg - h1h, ag - h1a
            if k in ("WHH", "WBH"):
                w = [h1h > h1a, h2h > h2a]
            elif k in ("WHA", "WBA"):
                w = [h1a > h1h, h2a > h2h]
            if k in ("WHH", "WHA"):
                return any(w) == (t[1] == "Y")
            if k in ("WBH", "WBA"):
                return all(w) == (t[1] == "Y")
            if k == "BHU":
                return (h1h + h1a < 1.5 and h2h + h2a < 1.5) == (t[1] == "Y")
            if k == "BHO":
                return (h1h + h1a > 1.5 and h2h + h2a > 1.5) == (t[1] == "Y")
            if k == "BKG":
                return ((h1h > 0 and h1a > 0) == (t[1][0] == "Y")) and ((h2h > 0 and h2a > 0) == (t[1][1] == "Y"))
            if k in ("SBH", "SBA"):
                x1, x2 = (h1h, h2h) if k == "SBH" else (h1a, h2a)
                return (x1 > 0 and x2 > 0) == (t[1] == "Y")
            if k in ("TMH", "TMA"):
                x1, x2 = (h1h, h2h) if k == "TMH" else (h1a, h2a)
                return {"1": x1 > x2, "E": x1 == x2, "2": x1 < x2}[t[1]]
            if k == "H1TC":
                return ((h1h + h1a) % 2 == 1) == (t[1] == "T")
        if k == "GM":
            gm = r.get("gm")
            if gm is None:
                return None
            return any(int(x) <= int(t[1]) for x in gm) == (t[2] == "Y")
        if k == "CHC":
            if r.get("hc") is None:
                return None
            d = int(r["hc"]) - int(r["ac"])
            side, h = t[1][0], float(t[1][1:])
            win = (d - h > 0) if side == "A" else (d + h > 0)
            return win == (t[2] == "1")
        if k == "H1YO":
            if r.get("hy1") is None:
                return None
            return ou(int(r["hy1"]) + int(r["ay1"]), t[1], t[2])
        if k == "KMB":
            if r.get("hc") is None or (t[3] != "0" and r.get("hy") is None):
                return None
            kart = int(r.get("hy") or 0) + int(r.get("ay") or 0) + int(r.get("hr") or 0) + int(r.get("ar") or 0)
            return hg + ag >= int(t[1]) and int(r["hc"]) + int(r["ac"]) >= int(t[2]) and (t[3] == "0" or kart >= int(t[3]))
        if k in ("KMTH", "KMTA"):
            if r.get("hc") is None:
                return None
            g, c = (hg, int(r["hc"])) if k == "KMTH" else (ag, int(r["ac"]))
            return g >= int(t[1]) and c >= int(t[2])
        if len(k) == 3 and k[:2] in ("SH", "ST", "FL"):
            kh, ka = {"SH": ("hsh", "ash"), "ST": ("hst", "ast"), "FL": ("hf", "af")}[k[:2]]
            if r.get(kh) is None or r.get(ka) is None:
                return None
            x, y_ = int(r[kh]), int(r[ka])
            w = k[2]
            if w == "T":
                return ou(x + y_, t[1], t[2])
            if w in ("H", "A"):
                return ou(x if w == "H" else y_, t[1], t[2])
            if w == "M":
                return res(x, y_) == t[1]
            return None
        if k in ("FG", "CN1", "CN3", "CN5") or k.startswith("CN") or k.startswith("H1CO") or k.startswith("H1CR"):
            return None                                # olay sirasi / ilk yari korner verisi yok
        if k.startswith("H1") or k.startswith("H2") or k in ("HTFT", "MORE"):
            if not has_ht:
                return None
            h2h, h2a = hg - h1h, ag - h1a
            if k == "HTFT":
                return res(h1h, h1a) == t[1] and res(hg, ag) == t[2]
            if k == "MORE":
                g1, g2 = h1h + h1a, h2h + h2a
                return {"1": g1 > g2, "E": g1 == g2, "2": g1 < g2}[t[1]]
            a, b = (h1h, h1a) if k.startswith("H1") else (h2h, h2a)
            kk = k[2:]
            if kk == "":
                return res(a, b) == t[1]
            if kk == "KG":
                return (a > 0 and b > 0) == (t[1] == "Y")
            if kk == "OU":
                return ou(a + b, t[1], t[2])
            if kk == "CS":
                return res(a, b) in t[1]
            if kk in ("TH", "TA"):
                return ou(a if kk == "TH" else b, t[1], t[2])
            if kk == "SC":
                return (a > 2 or b > 2) if t[1] == "OTHER" else (a == int(t[1]) and b == int(t[2]))
            if kk == "MSKG":
                return res(a, b) == t[1] and ((a > 0 and b > 0) == (t[2] == "Y"))
            if kk == "MSOU":
                return res(a, b) == t[1] and ou(a + b, 1.5, t[2])
            return None
        if k[0] == "C":
            if r.get("hc") is None:
                return None
            hc, ac = int(r["hc"]), int(r["ac"])
            if k == "CO":
                return ou(hc + ac, t[1], t[2])
            if k == "CR":
                return int(t[1]) <= hc + ac <= int(t[2])
            if k == "CTC":
                return ((hc + ac) % 2 == 1) == (t[1] == "T")
            if k == "CM":
                return res(hc, ac) == t[1]
            if k in ("CH", "CA"):
                return ou(hc if k == "CH" else ac, t[1], t[2])
            return None
        if k[0] == "Y":
            if r.get("hy") is None:
                return None
            hy, ay = int(r["hy"]), int(r["ay"])
            if k == "YO":
                return ou(hy + ay, t[1], t[2])
            if k in ("YH", "YA"):
                return ou(hy if k == "YH" else ay, t[1], t[2])
            if k == "YM":
                return res(hy, ay) == t[1]
            return None
        if k == "RED":
            if r.get("hr") is None:
                return None
            return ((int(r["hr"]) + int(r["ar"])) > 0) == (t[1] == "Y")
    except (ValueError, KeyError, IndexError):
        return None
    return None


def catalog():
    """Pazar kodu -> (grup, ad, sira). Dashboard ve karne adlari buradan alir."""
    lh, la = 1.5, 1.2
    M = [[pois(i, lh) * pois(j, la) for j in range(MAXG + 1)] for i in range(MAXG + 1)]
    return {x["id"]: (x["g"], x["n"], k) for k, x in enumerate(compute(M, 0.44, (5, 4, 20), (2, 2, 10), (0.1, 0.1),
                                                                       (13, 10, 12), (4.5, 3.5, 15), (12, 12, 25)))}
