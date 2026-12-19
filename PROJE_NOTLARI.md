# Deepnote Match Intelligence — Proje notları

Bu dosya, projeye sonradan katılan biri (insan ya da yapay zekâ, örneğin Gemini) için yazıldı. Projenin Gemini'den devralındığı andaki hâlini, o günden beri yapılanları ve her değişikliğin gerekçesini anlatır. Kurulum ve günlük kullanım `NASIL.txt` dosyasında.

---

## 1. Devralındığında proje neredeydi?

Gemini ile kurulan ilk sürümde şu dosyalar vardı:

| Dosya | Görevi |
|---|---|
| `fetch_fixtures.py` | Günün maçlarını The Odds API `/events` ile çekiyordu (kredisiz). |
| `fetch_odds.py` | 1X2 oranlarını çekiyordu (lig başına 1 kredi). |
| `sim_engine.py` | Tek tahmin motoru: football-data.co.uk bu sezon verisi + ClubElo + Monte Carlo. Bugün **Motor 1** olarak anılıyor. |
| `run_cycle.py` | Adımları sırayla çalıştıran döngü (Windows Görev Zamanlayıcı ile). |
| `check_apis.py` | API anahtarlarını test ediyordu. |
| Gemini paneli | `predictions_today.json` dosyasını elle yükleyerek gösteren HTML. |

**İncelemede bulunan sorunlar:**

- **Gol beklentisi şişkin.** xG yerine kullanılan "vekil xG" ölçeği hatalı. 5945 maçlık önbellekte ölçüldü: her takımda ×1,12, toplamda gol beklentisi ×~1,26. Bu hata **hâlâ düzeltilmedi**; düzeltmenin değerini karne ölçecek.
- **Model zayıflıkları:**
  - Küçük örneklem büzülmesi zayıf (k=4).
  - Dixon-Coles rho sabit, rakip gücüne göre düzeltme yok, tek sezon kullanılıyor.
  - Korner ve kart için Poisson kullanılıyor; Negatif Binom daha uygun.
  - Motivasyon/stil çarpanları ve Elo sabitleri test edilmemiş.
- **"Değer" hesabı döngüsel.** Model ile piyasa karşılaştırılıyordu ama modelin piyasadan iyi olduğu hiç ölçülmemişti.
- **Canlı oran sızıntısı.** Maç başladıktan sonra çekilen canlı oranlar maç öncesi oranın üzerine yazılıyor, sahte değer sinyali üretiyordu (bir örnekte EV +%88). Düzeltildi.
- **Ölçüm yoktu.** Tahminler hiçbir yere kalıcı yazılmıyordu; modelin isabeti bilinemiyordu.
- **Kredi sorunu.** Oran çekimi her döngüde yapıldığında 500 kredilik aylık hak ~10 günde bitiyordu.

---

## 2. Sonradan yapılanlar ve nedenleri

### 2.1 Ölçüm altyapısı (önce ölç, sonra düzelt)

**`log_predictions.py` — tahmin defteri.** Maçtan yaklaşık 45 dakika önce tahmini, o anki piyasa olasılığını ve oranları `history/predictions_log.jsonl` dosyasına **bir kez** yazar; kayıt sonradan değiştirilmez.
- Taze oran, ilk 11 ve simülasyon hazır olana kadar bekler; KO−20 dakikada zorla yazar.
- Maç başladıktan sonra üretilmiş tahmini reddeder.
- Neden: geriye dönük "ben demiştim" yanılgısını önlemek. Karne yalnız maç öncesi kilitlenmiş tahmini puanlar.

**`grade_results.py` — karne.** Sonuçları football-data CSV'lerinden, kupalarda Odds API `/scores` ile alır. Çıkardıkları:
- Pazar bazında log-loss ve Brier skoru, kalibrasyon tablosu.
- Model–piyasa karşılaştırması (eşleştirilmiş fark ve %95 güven aralığı).
- Değer sinyallerinin getirisi.
- Bütün iddaa pazarlarında favori isabeti.
- İlk 11 etkisi için Poisson regresyonu.

Karar eşiği: en az ~150 maç birikmeden "model iyi/kötü" denmez.

### 2.2 Kredi bütçesi

**`odds_budget.py` ve yeniden yazılan `fetch_odds.py`.**
- Toplu çekim takvimi:
  - Cuma 08:00 → Cuma, Cumartesi, Pazar.
  - Pazartesi → Pazartesi.
  - Salı → Salı ve Çarşamba (UEFA).
  - Perşembe → Perşembe.
- Öncelik-1 ligler: UEFA kupaları, Süper Lig ve 5 büyük lig. Bunlar maçtan 55–5 dakika önce, ilk 11 açıklandıktan sonra bir kez daha çekilir.
- P2/P3 ligler yalnız bütçe izin verirse yenilenir.
- Günlük harcama hakkı = (kalan − 40 yedek) / sıfırlanmaya kalan gün. Yedek bölgede yalnız P1 çekilir.
- Oranlar `odds_store.json` dosyasında saklanır; gün değişince kaybolmaz, başlamış maçın oranı güncellenmez.
- Simülasyon sonucu: ayda ~390 kredi. Bütün P1 maçlar taze oranla kaydedilir; genelde ~%83 taze.

### 2.3 Daha çok veri: ilk 11 ve hakem

**`fetch_lineups.py`.** API-Football ücretsiz planı kullanılıyor (günde 100 istek, dakika sınırı var, 429 alınca bekler).
- Maç eşleme ve hakem bilgisi `/fixtures?date` ile alınır.
- Kadro maçtan ≤55 dakika önce çekilir.
- Maç sonrası oyuncu istatistikleri `history/player_db.json` dosyasına yazılır.
- Bunlardan özellikler türetilir: ilk 11'in "hücum gücü oranı" (sahadaki XI'in 90 dakikadaki gol+asist katkısı / düzenli XI'inki), eksik düzenli oyuncular, kaleci değişimi, kapsama.

Bu özellikler `sim_engine` içinde `model_config.json` katsayılarıyla gol beklentisini değiştirebilir. Katsayılar **varsayılan 0**: karne anlamlı etki bulursa `grade_results.py --apply-lineup` ile açılır. Neden: kanıtsız ayar modeli bozabilir.

### 2.4 İkinci motor: PRO

**`match_simulator_pro.py` ve `pro_bridge.py`.**
- Gol modeli Dixon-Coles: 3 sezon, zaman ağırlıklı, rakip gücüne göre düzeltilmiş, rho tahmin ediliyor. Sonuç %20 ClubElo ile karıştırılır.
- Korner ve kart: takım katsayıları + Negatif Binom.
- Hakem kart çarpanı ve kırmızı kart olasılığı hesaplanır.
- **Piyasa oranı kullanmaz.** Bu yüzden piyasayla karşılaştırması döngüsel değildir.
- Kapsam: Süper Lig, 5 büyük lig, Eredivisie, Portekiz, ikinci ligler, 3. Liga, UEFA ve ulusal kupalar.

**Kupa maçları.** Gol modeli Elo farkı ile takımın kendi ligindeki gol ortamını birleştirir. Korner ve kart katsayısı yalnız **aynı ülkenin** liginden alınır; bu, "Inter Club d'Escaldes"in Serie A'daki Inter'e bağlanmasını engeller.

**Veri dayanıklılığı.** football-data indirmeleri `local_data/<KOD>_<SEZON>.csv` olarak kalıcı saklanır.
- Geçmiş sezonlar bir kez iner; bu sezon 12 saatte bir tazelenir.
- Site 3 kez hata verirse o çalışmada denemekten vazgeçilir; yedekler kullanılır (eski önbellek, Motor 1'in `fd_<LİG>.csv` kopyası).
- Veri yüklenemeden üretilen PRO tahmini `degraded` işaretlenir, deftere girmez ve saatte bir yeniden denenir.

Neden iki motor: hangisinin daha iyi olduğunu karne ölçsün; tek motora körü körüne güvenilmesin.

### 2.5 İddaa pazarları

**`iddaa_markets.py`.** iddaa.com bültenindeki ~270 pazar (51 grup) skor matrisinden ve korner/kart dağılımlarından hesaplanır: handikaplar, gol aralıkları, İY/MS, kombinasyonlar, korner/kart pazarları. `settle()` fonksiyonu sonuçla her pazarı puanlar. Motor 1 için aynı pazarlar onun gol/korner/kart ortalamalarından türetilir.

### 2.6 Panel

**`build_dashboard.py` ve `publish_dashboard.py`.**
- Kart düzeni ve logo Gemini panelinden alındı. Proje adı Aralık 2026'da "Dindot"tan **Deepnote**'a değişti (panel: "Deepnote Match Intelligence").
- Her maçın iki anı saklanır: **İlk 11 öncesi** ve **İlk 11 sonrası** (`history/snapshots/<gün>.json`). Maç başlayınca ikisi de dondurulur; yenilemede ya da gün değişiminde kaybolmaz.
- Geçmiş gün gün `data/<gün>.json` dosyalarında; panel ihtiyaç oldukça yükler.
- Rehber sekmesi bütün etiketleri açıklar.
- Panel GitHub Pages'te PWA olarak yayınlanır (`akedos7/deepnote-panel`, herkese açık). Gönderilen tek şey panel dosyalarıdır; gönderimden önce her dosyada API anahtarı aranır.

### 2.7 Bulutta çalışma

**`.github/workflows/deepnote.yml` ve `cloud_state.py`.** GitHub Actions (herkese açık depo) döngüyü 08:00–02:00 TRT arasında 15 dakikada bir çalıştırır (gece çalışmaz), böylece bilgisayarın açık olması gerekmez. Durum dosyaları depoya geri yazılır. Anahtarlar GitHub Secrets'ta durur. `cloud_state.py` her kayıttan önce bütün dosyalarda anahtarları arar ve ClubElo günlük dosyalarını budar.

---

### 2.8 Geriye dönük test ve kendi kendini ölçme (Aralık 2026)

**`backtest.py`.** 15 lig × 3 sezon football-data verisiyle ileri yürüyen test: her ay, yalnız o aydan önceki maçlarla PRO kurulur ve o ayın maçları tahmin edilir. Piyasa kıyası kapanış oranlarıyla yapılır.

İlk sonuçlar (6.343 maç):
- 1X2 ve 2.5 Üst'te **piyasa PRO'dan anlamlı olarak daha iyi**. Öğrenilen en iyi PRO+piyasa karışımı: PRO %0. Yani bu pazarlarda PRO kapanış oranına bilgi eklemiyor.
- Kart (beceri +%2–3), faul (+%4) ve korner (+%1) pazarlarında PRO'nun gerçek becerisi var. Bu pazarlarda piyasa oranı da çekilmiyor.
- PRO, 2.5 Üst ve KG pazarlarında aşırı emin (kalibrasyon eğimi ~0,6).
- **Hakem etkisi:** İngiltere'de 1.910 maçta hakem çarpanı sarı kart tahminini iyileştirmedi (ham ortalama da, "takımlara göre beklenene oran" yöntemi de). Yalnız kırmızı kartta küçük bir katkı var.
  - Bu yüzden PRO hakem çarpanını **yalnız test kanıtlarsa** uygular (`pro_bridge.referee_policy`); aksi halde çarpan bilgi olarak gösterilir.
  - Kontrol: rastgele hakem adlarıyla test "HAKEMSİZ DAHA İYİ" diyor, yani yöntem gürültüyü reddediyor.

**`fetch_history.py`.** Artan API-Football kotasıyla:
- Lig-sezon maç listeleri (hakem adlarıyla) çekilir ve football-data satırlarıyla eşleştirilir (`local_data/referees_<KOD>.csv`). Böylece hakem profili her ligde birikir.
- Bu sezonun oynanmış maçlarının oyuncu verisi (`/fixtures/players`) çekilir. "Düzenli 11" ve ilk 11 etkisi bundan hesaplanır, çünkü ücretsiz planın sezon oyuncu listesi kapalı olabilir.

**Puan durumu / motivasyon (`context_features.py`).** Her maç için maç öncesi tablo hesaplanır. Sezonun son 10 haftasında takım şöyle işaretlenir: "oynayacak şeyi yok", "üst sıra yarışında", "düşme hattında".
- 7.588 maçlık testte (1.571 sezon sonu maçı) gol tahminine katkısı yok.
- Sarı kart tahminini ileri yürüyen testte anlamlı iyileştiriyor. Etkinin çoğu genel sezon sonu düşüşü (×0.94); "rakibin oynayacak şeyi yok" ek ×0.94; diğer motivasyon durumları ~×1.0.
- PRO yalnız kanıtlanan kısmı (şu an sarı kart) uygular (`pro_bridge.context_policy`). Panel puan durumunu her maçta not olarak gösterir.
- Motor 1'deki elle girilen motivasyon/stil çarpanları (MUST_WIN, LOW_BLOCK…) hâlâ test edilmemiş.

**Oyun stili eşleşmesi (`style_features.py`).** Her takımın son 20 lig maçından şut payı, şut, isabet oranı, faul, çektiği faul ve korner profili çıkarılır. Eşleşme özellikleri PRO'nun takım katsayılarının üstüne eklenip ileri yürüyen testle ölçüldü (5.709 maç):
- **Gol:** anlamlı iyileşme. Baskınlık ×1.03, şut hacmi ×1.02, isabet oranı ×0.97 (yüksek isabet sürmüyor, ortalamaya döner).
- **Korner:** sınırda; tek başına üstünlük farkı ×1.07.
- **Sarı kart:** kötüleştiriyor.
- **Faul:** etkisiz.

PRO yalnız kanıtlanan pazara (şu an gol) uygular (`pro_bridge.style_policy`).

**Yorgunluk / rotasyon (`fatigue_features.py`).** Takımın bütün maçları bir takvimde birleştirilir: lig maçları football-data'dan, Avrupa ve ulusal kupa maçları API-Football listelerinden. Takım eşleşmesi, hakem eşleştirmesinden gelen API-Football takım numarasıyla yapılır.
- Özellikler: kısa dinlenme (≤3 gün), Avrupa maçından dönüş, 4 gün içinde Avrupa maçı (rotasyon), rakibe göre dinlenme üstünlüğü.
- Yalnız lig takvimiyle (kupa verisi yokken) etki bulunmadı. Bu beklenen bir sonuç, çünkü midweek Avrupa maçları görünmüyordu.
- Kupa listeleri `fetch_history.py` ile artan kotadan iniyor (12 turnuva × 5 sezon). Gelince test kendiliğinden yeniden çalışır; kanıtlanırsa PRO uygular (`pro_bridge.fatigue_policy`).

**Understat (`fetch_understat.py`, `understat_features.py`).** 5 büyük lig için takım-maç bazında xG/npxG, PPDA (pres yoğunluğu) ve deep verisi alınır: lig-sezon başına 1 istek, istekler arası 3 sn, geçmiş sezonlar bir kez.
- Son 10 maç profili, stil eşleşmesiyle aynı yöntemle ileri yürüyen testten geçer. Ölçülen, PRO'nun şut-bazlı xG vekilinin üstüne gerçek xG ve presin katkısıdır.
- Sofascore, FotMob ve benzerleri bilerek bağlanmadı. FotMob kullanım şartları otomatik veri çekmeyi açıkça yasaklıyor; Sofascore API erişimini lisanslamıyor ve bot koruması kullanıyor. Oyuncu reytingi ve ısı haritası bu yüzden yok.

**Oyuncu verisi (Aralık 2026).** API-Football maç sonu yanıtından artık her şey saklanıyor: dakika, gol, asist, reyting, şut, isabetli şut, kilit pas, top kapma, ikili mücadele, çalım, yaptığı/çektiği faul, kart. Ek istek yok.
- Understat lig isteğinden oyuncu sezon verisi (npxG, xA, dakika) da kaydediliyor (`understat_players_*`).
- İlk 11 ölçülerine eklenenler: reyting (sahadaki vs düzenli 11), faul eğilimi (az süre alanlar takım ortalamasına çekilir), Understat xG katkısı (5 büyük lig).
- Bu ölçüler henüz tahmine girmiyor; ileriye dönük veri birikince ilk 11 testine eklenecek.

**Panel v2 (18 Aralık 2026).** Şablon ayrı dosyada (`dashboard_template.html`).
- PRO ve Motor 1 ayrı paneller; düğmeyle ya da sağa-sola kaydırarak geçilir.
- Çoklu filtre; veri düzeyi renkleri ve filtresi; ☰ menü (Karne, Rehber, Yenile).
- Arayüz durumu `localStorage`'da saklanır. Veri `data/latest.json`'dan yerinde yenilenir, sayfa yeniden açılmaz.
- Karne motor bazında: favori isabeti, log-loss, piyasaya fark, haftalık kararlılık (`build_dashboard.engine_summary`).

**Temkin notları.** `pro_bridge` her maç için kart/faul/korner güveni üretir (iyi/orta/düşük) ve nedenlerini listeler: hakem yok, hakem geçmişi yok, hakem etkisi kanıtlanmadı, takımın kart geçmişi yok, kupa maçı, ilk 11 yok.

## 3. Bir döngüde veri akışı

```
run_cycle.py (15 dk)
 ├─ fetch_fixtures.py   gün değişince: maçlar → matches_today.json
 ├─ fetch_odds.py       bütçe planına göre oran → odds_store.json, matches_today.json
 ├─ fetch_lineups.py    hakem, ilk 11, oyuncu verisi → matches_today.json, history/
 ├─ fetch_history.py    artan kotayla geçmiş hakem + oyuncu verisi → local_data/referees_*.csv
 ├─ sim_engine.py       Motor 1 → predictions_today.json
 ├─ pro_bridge.py       PRO + iddaa pazarları → predictions_pro.json
 ├─ log_predictions.py  maç öncesi kilitli kayıt → history/predictions_log.jsonl
 ├─ grade_results.py    sonuç + karne → history/results.json, grade_report.txt
 ├─ backtest.py         günde bir: geriye dönük test → history/backtest_report.txt, backtest_summary.json
 ├─ build_dashboard.py  anlık görüntüler + panel → history/snapshots/, dashboard.html, data/
 └─ publish_dashboard.py → GitHub Pages
```

## 4. Değişmeyecek kurallar

1. **API anahtarları** hiçbir dosyada, panelde ya da depoda görünmez. `.env` hiçbir yere gönderilmez. SSL doğrulaması kapatılmaz.
2. **Defter kaydı değiştirilmez.** Maç başladıktan sonra üretilen tahmin deftere girmez.
3. **Model değişikliği kanıtla yapılır.** Karne ~150+ maçla anlamlı fark göstermeden "model iyileşti" denmez.
4. **Kredi bütçeleri aşılmaz.** Odds API ayda 500 kredi, ayın 1'inde sıfırlanır. API-Football günde 100 istek, 03:00 TRT'de sıfırlanır.
5. Tek maç sonucuyla model yargılanmaz.

## 5. Açık işler

- `sim_engine` xG ölçek hatası ve diğer model zayıflıkları (bölüm 1). Düzeltme yapıldıysa karne öncesi/sonrası karşılaştırmasıyla değerlendirilmeli.
- Geriye dönük testte Motor 1 ve ClubElo yok (o günkü veri yapısı saklanmadı); kupa maçları football-data'da olmadığı için testte yok.
- PRO'nun Alt/Üst ve KG aşırı-eminliği için model düzeyinde düzeltme (gol varyansı) denenmedi.
- İlk 11 katsayıları karnenin anlamlılık kararını bekliyor.
- Odds API `/scores` biçimi ve takım adı eşleşmeleri gerçek veriyle izlenmeli. Eşleşmeyen adlar için `local_data/clubelo_aliases.json` kullanılır.

## Panel v2.1 (18.12.2026) — renk anlamı ve kupa maçı sonuçları
- Renkler tek anlama indirildi: MAVİ = motorun en olası gördüğü (görüş), YEŞİL KALIN ÇERÇEVE = maçta gerçekleşen (yalnız biten maçlar), ✓/✗ = motorun seçimi tuttu mu. Yuvarlanınca eşit çıkan seçeneklerin hepsi mavi. Biten maçta detayın başında açıklama satırı var.
- Kupa/UEFA maçlarında football-data yok; Odds API /scores yalnız skor verir. fetch_lineups artık maç bitince tek istekle `/fixtures?id=` çağırır: 90 dk skor, ilk yarı, korner, sarı/kırmızı ve oyuncu istatistikleri (eski `/fixtures/players` isteğinin yerine, ek istek yalnız ilk 11'i çekilmemiş maçlar için).
  - history/af_links.json: match_id → API-Football maç kimliği (gece yarısını aşan maçlar için kalıcı, 5 günde temizlenir).
  - history/af_results.json: maç sonu özeti. Öncelik: kupa/UEFA → ilk 11'i çekilmiş ligler → diğer ligler (kota artarsa).
  - grade_results: bekleyen maçları önce bundan puanlar (Odds API kredisi harcamaz), var olan sonuçlarda eksik ilk yarı/korner/kart alanlarını doldurur.
  - build_dashboard: results.json + af_results birleştirilir; panel sonucu grade_results'ın 12 saatlik döngüsünü beklemeden gösterir.

## Kupon motoru (18.12.2026)
- Vizyon dokümanı: Claude Docs "Deepnote Kupon Motoru — Vizyon". Aşama 1 (coupon_backtest.py): 16.6 bin maç, 5 sezon; MS/ÇŞ/2.5 ayaklarıyla hiçbir profil kâr etmedi (piyasa Banko %−7…−15, Sürpriz %−33…−42; PRO bu pazarlarda aşırı emin). Kupon veri toplama aracıdır.
- Oranlar: API-Football ücretsiz planı (fetch_lineups.fetch_af_odds). Bir ligin günün ilk maçına ≤4 saat kala lig+tarih başına tek istek; şirketlerin ORTALAMA oranı matches_today[].af_odds.o (katalog kimlikleriyle: MS_, CS_, OU_, KG_, H1_, HTFT_, CO_, CH_, CA_, YO_). Oran yoksa saatte bir, en fazla 3 deneme. Kart oranı Süper Lig maçında yoktu; büyük liglerde kontrol edilecek.
- Panel: Kupon sekmesi (v2, 18.12 gece). Yüzde modu (yalnız olasılık, adil oran 1/p) ve Harman modu (olasılık + şirket ortalama oranı, değer).
  - Beş kademe = AYAK olasılık bandı (TIERS): Toprak %80–95 (banko), Su %65–80, Rüzgâr %50–65, Ateş %35–50, Şimşek %15–35. Kupon kademesi toplam tutma olasılığına göre (cp bantları). Birden fazla kademe seçilince her seçilenden en az bir ayak.
  - Aday havuzu motorun tüm kataloğu (51 grup, 269 seçenek), 7 aile: Taraf, Gol, Kombo, Yarı, Skor, Korner, Kart (FAMOF). Seçimde önce aile eşit şansla, sonra aile içinde puanla (log p, ölçülmüş pazar bonusu, Harman'da değer).
  - Olasılık: oranı olan grupta piyasa (de-vig); MS/ÇŞ/Alt-Üst/KG'de piyasa yoksa PRO ×0.85 + eşit ×0.15; diğerleri PRO, yoksa Motor 1. MEASURED dışındaki aileler "ölçülmedi" etiketli.
  - Maç sayısı en az–en çok (1–12), hedef toplam oran isteğe bağlı. Bir maçtan bir ayak.
  - Motorun hesaplamadığı iddaa pazarları: oyuncu, takım istatistiği (şut/faul/taç/ofsayt), özel bahisler, gol+korner+kart kombo; ayrıca hesaplanabilir ama eklenmemiş: kaç farkla kazanır, yarı kazanır, her iki yarıda Alt/Üst 1.5, 1Y&2Y KG, MS+Alt/Üst 4.5, korner handikap, 1Y kart.
- Arşiv telefonda (localStorage deepnote_kupon_v1); ayaklar gün dosyalarındaki r vektörüyle ✓/✗; sanal kasa her kupon 1 birim. "Dışa aktar" → coupons/*.json → build_dashboard.coupon_ledger() bulutta puanlar (D.ck).

## Pazar kataloğu v2 (19.12.2026)
- iddaa_markets.compute: 269 → 481 seçenek. YENİ PAZARLAR HEP SONA EKLENİR (panel vektörleri katalog sırasına bağlı; eski 269 kimliğin sırası değişmedi).
  Yeni: Hangi Takım Kaç Farkla (MARG), MS+Alt/Üst 4.5, Ev/Dep Yarı Kazanır (WHH/WHA), Her İki Yarıyı Kazanır (WBH/WBA), Her İki Yarıda Alt/Üst 1.5 (BHU/BHO),
  1. ve 2. Yarıda KG (BKG), Ev/Dep Her İki Yarıda Gol (SBH/SBA), Hangi Yarıda Daha Fazla Gol (TMH/TMA), 1. Yarı Tek/Çift (H1TC), Gol Dakika Aralığı 0-5…0-30 (GM, yaklaşık),
  Korner Handikap (CHC_A/H), 1. Yarı Sarı Kart (H1YO, yaklaşık %40 pay), Karşılaşma Kombo gol+korner+kart (KMB), Takım Kombo gol+korner (KMTH/KMTA),
  Toplam/Ev/Dep Şut (SHT/SHH/SHA), İsabetli Şut (STT/STH/STA), Faul (FLT/FLH/FLA), Hangi Takım Daha Çok Şut/İsabetli/Faul (SHM/STM/FLM).
- match_simulator_pro.STATS'a shots (HS/AS) ve sot (HST/AST) eklendi; pro_bridge.iddaa_for şut/isabetli/faul (hakem faul çarpanıyla) dağılımlarını geçirir. BRIDGE_VERSION 8.
- Geriye dönük beceri (16.672 maç): toplam şut 24.5 %+3.7, isabetli 8.5 %+3.0, ev şut %+7.5, ev isabetli %+5.9, faul %+4.7, korner 9.5 %+1.0. Bu yüzden panelde şut/isabetli/faul "ölçüldü".
- Sonuç verisi: fetch_lineups.parse_fixture_result artık hsh/ash (şut), hst/ast (isabetli), hf/af (faul), hoff/aoff (ofsayt), gm (90 dk gol dakikaları), hy1/ay1 (ilk yarı sarı) yazar; football-data satırları da HS/HST/HF taşır.
- Kombo pazarları bileşenleri bağımsız sayar (gol-korner ilişkisi ölçülmedi). Lig verisi olmayan kupa maçlarında şut/faul havuz ortalamasıdır (takıma özel değil; "düşük veri").
- API-Football koruması: üst üste 3 hatada o turda durur, günlük kota hatasında gün boyu durur, hatalar af_state.json "last_errors"a yazılır; maç sonu isteği bir maç için en fazla 4 kez denenir.
- 19.12 sabahı tespit: her döngüde ~21 istek hatayla dönüyordu (sayaç 399, API'nin kalanı 99'da sabit), bugünün eşleştirmesi yapılamadı. Hata metni bulut kaydında; nedeni belirlenecek.

## API-Football askıya alma ve sabit IP (19.12.2026)
- 19.12 sabahı hesap askıya alındı ("Your account is suspended"). Destek: tek hesap ve düşük kullanımda neden GitHub Actions'ın paylaşılan IP'leri (başka kullanıcıların trafiği). Çözüm: sabit çıkış IP'si.
- fetch_lineups.AF: AF_PROXY ortam değişkeni varsa (http://kullanici:sifre@IP:port) bütün API-Football istekleri o aktarıcıdan çıkar; fetch_history de aynı sınıfı kullanır. AF_PROXY GitHub Secret'tır; sızıntı taraması (cloud_state, publish_dashboard) onu da arar.
- hetzner_af_proxy.sh: Hetzner'e tinyproxy kurar; şifreli (BasicAuth), yalnız v3.football.api-sports.io'ya izinli, port 8899. Sonunda AF_PROXY değerini yazar.
- "suspended" ya da günlük kota hatası görülünce o gün API-Football'a istek atılmaz (af_state.exhausted_day); hatalar af_state.last_errors'ta.
