import os
import json
import time
import threading
from datetime import datetime, timedelta
import telebot
from telebot import apihelper, types
from telebot.apihelper import ApiTelegramException
from dotenv import load_dotenv

# PythonAnywhere ücretsiz sunucu ortamı algılanırsa proxy devreye alınır
if "PYTHONANYWHERE_DOMAIN" in os.environ:
    apihelper.proxy = {
        "http": "http://proxy.server:3128",
        "https": "http://proxy.server:3128"
    }

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")

if not TOKEN:
    raise ValueError("BOT_TOKEN ortam değişkeni (.env) tanımlanmamış!")

bot = telebot.TeleBot(TOKEN, threaded=True, num_threads=4)

# Dosya yolları
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AJANDA_FILE = os.path.join(BASE_DIR, "ajanda.json")
RUTINLER_FILE = os.path.join(BASE_DIR, "rutinler.json")
ALARMLAR_FILE = os.path.join(BASE_DIR, "alarmlar.json")
AYARLAR_FILE = os.path.join(BASE_DIR, "ayarlar.json")

# Thread-safe dosya erişim kilidi
DOSYA_KILIDI = threading.RLock()

MENU_BUTONLARI = {
    "📋 Bugünün Görevleri",
    "📊 Günlük Sayaçlar",
    "➕ Görev Ekle",
    "🚮 Görev Sil",
    "🔁 Sabit Rutin Ekle",
    "⏰ Kurulu Alarmlar",
    "🔔 Alarm Kur",
    "📅 Ajanda Geçmişi",
    "ℹ️ Yardım"
}

VARSAYILAN_AYARLAR = {
    "chat_id": None,
    "sabah_ozet": "08:00",
    "ogle_ozet": "12:00",
    "aksam_ozet": "18:00",
    "son_sabah_tarih": "",
    "son_ogle_tarih": "",
    "son_aksam_tarih": ""
}


# --- ATOMİK VE THREAD-SAFE VERİ YÖNETİMİ ---

def veri_yukle(dosya_yolu, varsayilan):
    with DOSYA_KILIDI:
        if not os.path.exists(dosya_yolu):
            veri_kaydet(dosya_yolu, varsayilan)
            return varsayilan.copy() if isinstance(varsayilan, (dict, list)) else varsayilan
        try:
            with open(dosya_yolu, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return varsayilan.copy() if isinstance(varsayilan, (dict, list)) else varsayilan


def veri_kaydet(dosya_yolu, veri):
    """Önce geçici dosyaya yazar, ardından atomik olarak asıl dosyanın üzerine taşır."""
    with DOSYA_KILIDI:
        gecici_yol = f"{dosya_yolu}.tmp"
        with open(gecici_yol, "w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False, indent=4)
        os.replace(gecici_yol, dosya_yolu)


def bugun_str():
    return datetime.now().strftime("%Y-%m-%d")


def gun_sayfasini_getir(tarih=None):
    """Belirtilen tarihin ajanda sayfasını getirir; yoksa sabit rutinlerle yeni sayfa oluşturur."""
    if tarih is None:
        tarih = bugun_str()

    with DOSYA_KILIDI:
        ajanda = veri_yukle(AJANDA_FILE, {})
        if tarih not in ajanda:
            sabit_rutinler = veri_yukle(RUTINLER_FILE, [])
            gunluk_gorevler = [
                {"ad": r, "rutin": True, "tamamlandi": False}
                for r in sabit_rutinler
            ]
            ajanda[tarih] = {
                "gorevler": gunluk_gorevler,
                "sayaclar": {
                    "su": {"ad": "💧 Su Tüketimi", "mevcut": 0, "hedef": 3500, "adim": 500, "birim": "ml"},
                    "kitap": {"ad": "📖 Kitap Okuma", "mevcut": 0, "hedef": 10, "adim": 5, "birim": "sayfa"}
                }
            }
            veri_kaydet(AJANDA_FILE, ajanda)

        return ajanda, ajanda[tarih]


def ilerleme_cubugu(mevcut, hedef):
    oran = min(mevcut / hedef, 1.0) if hedef > 0 else 0
    dolu = int(oran * 10)
    return f"{'█' * dolu}{'░' * (10 - dolu)} %{int(oran * 100)}"


def guvenli_mesaj_duzenle(metin, chat_id, message_id, reply_markup=None):
    """Aynı içeriğe çift tıklamalarda oluşan Telegram 'message is not modified' hatasını yutar."""
    try:
        bot.edit_message_text(
            metin,
            chat_id=chat_id,
            message_id=message_id,
            parse_mode="Markdown",
            reply_markup=reply_markup
        )
    except ApiTelegramException as e:
        if "message is not modified" not in str(e):
            raise


# --- KLAVYE VE GÖRÜNÜM OLUŞTURUCULAR ---

def ana_menu_klavyesi():
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    butonlar = [types.KeyboardButton(metin) for metin in [
        "📋 Bugünün Görevleri", "📊 Günlük Sayaçlar",
        "➕ Görev Ekle", "🔁 Sabit Rutin Ekle",
        "⏰ Kurulu Alarmlar", "🔔 Alarm Kur",
        "📅 Ajanda Geçmişi", "ℹ️ Yardım"
    ]]
    markup.add(*butonlar)
    return markup


def gun_islem_klavyesi(tarih):
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("🏁 Günü Tamamla", callback_data=f"gun_tamamla_{tarih}"),
        types.InlineKeyboardButton("🗑️ Günü Sil", callback_data=f"gun_sil_{tarih}")
    )
    return markup


def gorev_listesi_gorunumu(tarih=None):
    if tarih is None:
        tarih = bugun_str()

    _, sayfa = gun_sayfasini_getir(tarih)
    gorevler = sayfa["gorevler"]
    markup = types.InlineKeyboardMarkup(row_width=2)

    if not gorevler:
        markup.add(types.InlineKeyboardButton("🗑️ Günü Sil", callback_data=f"gun_sil_{tarih}"))
        return f"📋 **{tarih}** tarihli ajanda sayfasında kayıtlı görev yok.", markup

    satirlar = [f"📋 **Ajanda — {tarih}**\n_(Tamamlanan görevler ajandada saklanır)_\n"]
    butonlar = []

    for idx, g in enumerate(gorevler):
        ikon = "✅" if g.get("tamamlandi") else "⬜"
        rutin_etiket = " 🔁" if g.get("rutin") else ""
        satirlar.append(f"{ikon} **{idx + 1}.** {g['ad']}{rutin_etiket}")

        buton_metni = f"↩️ {idx + 1}. Geri Al" if g.get("tamamlandi") else f"✅ {idx + 1}. Tamamla"
        butonlar.extend([
            types.InlineKeyboardButton(buton_metni, callback_data=f"gorev_ok_{tarih}_{idx}"),
            types.InlineKeyboardButton(f"🗑️ {idx + 1}. Sil", callback_data=f"gorev_sil_{tarih}_{idx}")
        ])

    butonlar.extend([
        types.InlineKeyboardButton("🏁 Günü Tamamla", callback_data=f"gun_tamamla_{tarih}"),
        types.InlineKeyboardButton("🗑️ Günü Sil", callback_data=f"gun_sil_{tarih}")
    ])
    markup.add(*butonlar)

    return "\n".join(satirlar), markup


def sayac_gorunumu(tarih=None):
    if tarih is None:
        tarih = bugun_str()

    _, sayfa = gun_sayfasini_getir(tarih)
    su = sayfa["sayaclar"]["su"]
    kitap = sayfa["sayaclar"]["kitap"]

    metin = (
        f"📊 **Günlük Sayaçlar ({tarih}):**\n_(Her günün verisi kendi tarihinde saklanır)_\n\n"
        f"**{su['ad']}:** {su['mevcut']} / {su['hedef']} {su['birim']}\n"
        f"`{ilerleme_cubugu(su['mevcut'], su['hedef'])}`\n\n"
        f"**{kitap['ad']}:** {kitap['mevcut']} / {kitap['hedef']} {kitap['birim']}\n"
        f"`{ilerleme_cubugu(kitap['mevcut'], kitap['hedef'])}`"
    )

    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton(f"+{su['adim']} {su['birim']} 💧", callback_data=f"sayac_su_artir_{tarih}"),
        types.InlineKeyboardButton(f"-{su['adim']} {su['birim']} 💧", callback_data=f"sayac_su_azalt_{tarih}"),
        types.InlineKeyboardButton(f"+{kitap['adim']} {kitap['birim']} 📖", callback_data=f"sayac_kitap_artir_{tarih}"),
        types.InlineKeyboardButton(f"-{kitap['adim']} {kitap['birim']} 📖", callback_data=f"sayac_kitap_azalt_{tarih}")
    )
    return metin, markup


def alarm_listesi_gorunumu():
    alarmlar = veri_yukle(ALARMLAR_FILE, [])
    if not alarmlar:
        return "⏰ Kurulu alarm bulunmuyor.", None

    satirlar = ["⏰ **Kurulu Alarmlar:**\n"]
    markup = types.InlineKeyboardMarkup(row_width=1)
    butonlar = []

    for idx, alarm in enumerate(alarmlar):
        tip = "1️⃣ Tek Sefer" if alarm.get("tek_sefer") else "🔁 Her Gün"
        satirlar.append(f"**{idx + 1}.** `{alarm['saat']}` ({tip}) — {alarm['gorev']}")
        butonlar.append(
            types.InlineKeyboardButton(
                f"🗑️ {idx + 1}. Sil ({alarm['saat']} - {alarm['gorev'][:15]})",
                callback_data=f"alarm_sil_{idx}"
            )
        )

    markup.add(*butonlar)
    return "\n".join(satirlar), markup


def gun_ozeti_olustur(tarih, baslik=None):
    _, sayfa = gun_sayfasini_getir(tarih)
    gorevler = sayfa["gorevler"]
    su = sayfa["sayaclar"]["su"]
    kitap = sayfa["sayaclar"]["kitap"]

    if baslik is None:
        baslik = f"📅 Ajanda Kaydı — {tarih}"

    toplam = len(gorevler)
    biten = sum(1 for g in gorevler if g.get("tamamlandi"))

    satirlar = [
        f"**{baslik}**\n",
        f"📌 **Tamamlanan:** {biten} / {toplam}"
    ]

    if gorevler:
        for g in gorevler:
            ikon = "✅" if g.get("tamamlandi") else "⬜"
            satirlar.append(f"  {ikon} {g['ad']}")
    else:
        satirlar.append("  _Bu tarihte görev kaydı yok._")

    satirlar.append(
        f"\n💧 **Su:** {su['mevcut']}/{su['hedef']} {su['birim']} (`{ilerleme_cubugu(su['mevcut'], su['hedef'])}`)\n"
        f"📖 **Kitap:** {kitap['mevcut']}/{kitap['hedef']} {kitap['birim']} (`{ilerleme_cubugu(kitap['mevcut'], kitap['hedef'])}`)"
    )
    return "\n".join(satirlar)


# --- ADIM YAKALAYICI YARDIMCISI (MENÜ ÇAKIŞMA ÖNLEYİCİ) ---

def adim_kesildi_mi(message):
    """Kullanıcı giriş beklerken menü butonuna veya komuta basarsa adımı temizce iptal edip yönlendirir."""
    if not message.text:
        return True
    metin = message.text.strip()
    if metin.lower() in {"iptal", "/iptal"}:
        bot.send_message(message.chat.id, "❌ İşlem iptal edildi.", reply_markup=ana_menu_klavyesi())
        return True
    if metin in MENU_BUTONLARI or metin.startswith("/"):
        bot.process_new_messages([message])
        return True
    return False


# --- BAŞLANGIÇ VE YARDIM ---

@bot.message_handler(commands=["start", "yardim"])
@bot.message_handler(func=lambda m: m.text == "ℹ️ Yardım")
def baslangic(message):
    with DOSYA_KILIDI:
        ayarlar = veri_yukle(AYARLAR_FILE, VARSAYILAN_AYARLAR)
        ayarlar["chat_id"] = message.chat.id
        veri_kaydet(AYARLAR_FILE, ayarlar)
    gun_sayfasini_getir()

    metin = (
        "Merhaba! Dijital ajanda botun aktif.\n"
        "Hiçbir verin sıfırlanmaz; her gün kendi tarihiyle arşivlenir.\n\n"
        "• **📋 Bugünün Görevleri:** O günün görevlerini tikle, günü tamamla veya sil.\n"
        "• **➕ Görev Ekle:** Sadece bugünün sayfasına görev ekler.\n"
        "• **🔁 Sabit Rutin Ekle:** Her yeni günün ajanda sayfasına otomatik eklenen alışkanlık tanımlar.\n"
        "• **📅 Ajanda Geçmişi:** Geçmiş günlerin sayfalarını açıp kayıtlarını incelersin.\n"
        f"• **Yoklama Saatleri:** `{ayarlar['sabah_ozet']}` | `{ayarlar['ogle_ozet']}` | `{ayarlar['aksam_ozet']}`"
    )
    bot.send_message(message.chat.id, metin, parse_mode="Markdown", reply_markup=ana_menu_klavyesi())


# --- GÖREV VE SABİT RUTİN EKLEME ---

@bot.message_handler(func=lambda m: m.text in ["➕ Görev Ekle", "🔁 Sabit Rutin Ekle"])
def buton_gorev_sor(message):
    bot.clear_step_handler_by_chat_id(message.chat.id)
    rutin_mi = (message.text == "🔁 Sabit Rutin Ekle")
    etiket = "her yeni günün ajandasına otomatik eklenecek **sabit rutinini**" if rutin_mi else "**bugünün ajandasına** eklenecek görevi"
    msg = bot.send_message(
        message.chat.id,
        f"✍️ Lütfen {etiket} yazıp gönder:\n_(İptal için `iptal` yaz)_",
        parse_mode="Markdown"
    )
    bot.register_next_step_handler(msg, adim_gorev_kaydet, rutin_mi)


def adim_gorev_kaydet(message, rutin_mi):
    if adim_kesildi_mi(message):
        return

    icerik = message.text.strip()
    bugun = bugun_str()

    with DOSYA_KILIDI:
        ajanda, sayfa = gun_sayfasini_getir(bugun)
        sayfa["gorevler"].append({
            "ad": icerik,
            "rutin": rutin_mi,
            "tamamlandi": False
        })
        veri_kaydet(AJANDA_FILE, ajanda)

        if rutin_mi:
            rutinler = veri_yukle(RUTINLER_FILE, [])
            if icerik not in rutinler:
                rutinler.append(icerik)
                veri_kaydet(RUTINLER_FILE, rutinler)

    tur = "🔁 Sabit rutin (Bugüne ve gelecek günlere eklendi)" if rutin_mi else f"✅ Görev ({bugun} sayfasına eklendi)"
    bot.send_message(
        message.chat.id,
        f"{tur}:\n**{icerik}**",
        parse_mode="Markdown",
        reply_markup=ana_menu_klavyesi()
    )


# --- ESNEK ALARM KURMA ---

@bot.message_handler(func=lambda m: m.text == "🔔 Alarm Kur")
def buton_alarm_sor(message):
    bot.clear_step_handler_by_chat_id(message.chat.id)
    msg = bot.send_message(
        message.chat.id,
        "⏰ Alarm formatını yazıp gönder:\n\n"
        "• **Her gün için:** `14:30 Antrenman`\n"
        "• **Tek seferlik saat:** `tek 18:00 Kargoyu al`\n"
        "• **Dakika sonrası:** `30dk Yemeği kontrol et`\n"
        "_(İptal için `iptal` yaz)_",
        parse_mode="Markdown"
    )
    bot.register_next_step_handler(msg, adim_alarm_kaydet)


def adim_alarm_kaydet(message):
    if adim_kesildi_mi(message):
        return

    metin = message.text.strip()
    tek_sefer = False
    saat_str = ""
    gorev_metni = ""

    parcalar = metin.split(maxsplit=1)
    if len(parcalar) >= 2 and parcalar[0].lower().endswith("dk") and parcalar[0][:-2].isdigit():
        dakika = int(parcalar[0][:-2])
        hedef_zaman = datetime.now() + timedelta(minutes=dakika)
        saat_str = hedef_zaman.strftime("%H:%M")
        gorev_metni = parcalar[1]
        tek_sefer = True
    elif parcalar[0].lower() == "tek":
        alt_parcalar = metin.split(maxsplit=2)
        if len(alt_parcalar) < 3:
            bot.send_message(message.chat.id, "❌ Örnek: `tek 18:00 Toplantı`", parse_mode="Markdown", reply_markup=ana_menu_klavyesi())
            return
        saat_str = alt_parcalar[1]
        gorev_metni = alt_parcalar[2]
        tek_sefer = True
    else:
        if len(parcalar) < 2:
            bot.send_message(message.chat.id, "❌ Eksik format. Örnek: `09:30 Su iç`", parse_mode="Markdown", reply_markup=ana_menu_klavyesi())
            return
        saat_str, gorev_metni = parcalar[0], parcalar[1]

    try:
        datetime.strptime(saat_str, "%H:%M")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Saat formatı hatalı. Örnek: `08:30`", parse_mode="Markdown", reply_markup=ana_menu_klavyesi())
        return

    with DOSYA_KILIDI:
        alarmlar = veri_yukle(ALARMLAR_FILE, [])
        alarmlar.append({
            "chat_id": message.chat.id,
            "saat": saat_str,
            "gorev": gorev_metni,
            "tek_sefer": tek_sefer,
            "son_tetiklenme": ""
        })
        veri_kaydet(ALARMLAR_FILE, alarmlar)

    tur = "1️⃣ Tek seferlik" if tek_sefer else "🔁 Her gün"
    bot.send_message(
        message.chat.id,
        f"⏰ Alarm kuruldu ({tur}): **{saat_str}** -> _{gorev_metni}_",
        parse_mode="Markdown",
        reply_markup=ana_menu_klavyesi()
    )


# --- MENÜ GÖRÜNÜMLERİ VE AJANDA GEÇMİŞİ ---

@bot.message_handler(commands=["liste"])
@bot.message_handler(func=lambda m: m.text == "📋 Bugünün Görevleri")
def gorev_listele(message):
    metin, markup = gorev_listesi_gorunumu(bugun_str())
    bot.send_message(message.chat.id, metin, parse_mode="Markdown", reply_markup=markup)


@bot.message_handler(commands=["sayac"])
@bot.message_handler(func=lambda m: m.text == "📊 Günlük Sayaçlar")
def sayaclari_goster(message):
    metin, markup = sayac_gorunumu(bugun_str())
    bot.send_message(message.chat.id, metin, parse_mode="Markdown", reply_markup=markup)


@bot.message_handler(commands=["alarmlar"])
@bot.message_handler(func=lambda m: m.text == "⏰ Kurulu Alarmlar")
def alarmlari_listele(message):
    metin, markup = alarm_listesi_gorunumu()
    bot.send_message(message.chat.id, metin, parse_mode="Markdown", reply_markup=markup)


@bot.message_handler(commands=["gecmis", "ajanda"])
@bot.message_handler(func=lambda m: m.text == "📅 Ajanda Geçmişi")
def ajanda_gecmisi_goster(message):
    gun_sayfasini_getir()
    ajanda = veri_yukle(AJANDA_FILE, {})
    tarihler = sorted(ajanda.keys(), reverse=True)[:14]

    markup = types.InlineKeyboardMarkup(row_width=2)
    butonlar = []
    for t in tarihler:
        sayfa = ajanda[t]
        toplam = len(sayfa["gorevler"])
        biten = sum(1 for g in sayfa["gorevler"] if g.get("tamamlandi"))
        butonlar.append(types.InlineKeyboardButton(f"📅 {t} ({biten}/{toplam})", callback_data=f"ajanda_bak_{t}"))
    markup.add(*butonlar)

    bot.send_message(
        message.chat.id,
        "📖 **Ajanda Sayfaları (Son 14 Gün):**\nİncelemek istediğin tarihi seç:",
        parse_mode="Markdown",
        reply_markup=markup
    )


# --- INLINE BUTON YÖNETİCİSİ ---

@bot.callback_query_handler(func=lambda call: True)
def buton_tiklama_yonetici(call):
    veri = call.data

    # 1. Görev Tamamlama / Geri Alma / Silme
    if veri.startswith("gorev_ok_") or veri.startswith("gorev_sil_"):
        _, islem, tarih, indeks_str = veri.split("_")
        indeks = int(indeks_str)

        with DOSYA_KILIDI:
            ajanda, sayfa = gun_sayfasini_getir(tarih)
            gorevler = sayfa["gorevler"]

            if not (0 <= indeks < len(gorevler)):
                bot.answer_callback_query(call.id, "⚠️ Bu görev artık listede değil.")
                return

            if islem == "sil":
                silinen = gorevler.pop(indeks)
                veri_kaydet(AJANDA_FILE, ajanda)
                bot.answer_callback_query(call.id, f"🗑️ Kayıttan silindi: {silinen['ad']}")
            else:
                gorevler[indeks]["tamamlandi"] = not gorevler[indeks].get("tamamlandi", False)
                veri_kaydet(AJANDA_FILE, ajanda)
                durum = "Tamamlandı ✅" if gorevler[indeks]["tamamlandi"] else "Geri alındı ↩️"
                bot.answer_callback_query(call.id, f"{durum}: {gorevler[indeks]['ad']}")

        yeni_metin, yeni_markup = gorev_listesi_gorunumu(tarih)
        guvenli_mesaj_duzenle(yeni_metin, call.message.chat.id, call.message.message_id, yeni_markup)

    # 2. Su ve Kitap Sayaçları
    elif veri.startswith("sayac_"):
        _, tur, islem, tarih = veri.split("_")
        with DOSYA_KILIDI:
            ajanda, sayfa = gun_sayfasini_getir(tarih)
            sayac = sayfa["sayaclar"][tur]

            if islem == "artir":
                sayac["mevcut"] += sayac["adim"]
                bildirim = f"+{sayac['adim']} {sayac['birim']} eklendi!"
            else:
                sayac["mevcut"] = max(0, sayac["mevcut"] - sayac["adim"])
                bildirim = f"-{sayac['adim']} {sayac['birim']} düşüldü."

            veri_kaydet(AJANDA_FILE, ajanda)

        bot.answer_callback_query(call.id, bildirim)
        yeni_metin, yeni_markup = sayac_gorunumu(tarih)
        guvenli_mesaj_duzenle(yeni_metin, call.message.chat.id, call.message.message_id, yeni_markup)

    # 3. Ajanda Geçmişinden Tarih Sayfası Görüntüleme
    elif veri.startswith("ajanda_bak_"):
        tarih = veri.replace("ajanda_bak_", "", 1)
        ozet = gun_ozeti_olustur(tarih)
        bot.answer_callback_query(call.id, f"{tarih} sayfası açıldı")
        bot.send_message(
            call.message.chat.id,
            ozet,
            parse_mode="Markdown",
            reply_markup=gun_islem_klavyesi(tarih)
        )

    # 4. Günü Tamamla
    elif veri.startswith("gun_tamamla_"):
        tarih = veri.replace("gun_tamamla_", "", 1)
        with DOSYA_KILIDI:
            ajanda, sayfa = gun_sayfasini_getir(tarih)
            for g in sayfa["gorevler"]:
                g["tamamlandi"] = True
            veri_kaydet(AJANDA_FILE, ajanda)

        bot.answer_callback_query(call.id, f"🏁 {tarih} günü tamamlandı!")
        ozet = gun_ozeti_olustur(tarih, f"🏁 Gün Tamamlandı — {tarih}")
        guvenli_mesaj_duzenle(ozet, call.message.chat.id, call.message.message_id, gun_islem_klavyesi(tarih))

    # 5. Günü Sil
    elif veri.startswith("gun_sil_"):
        tarih = veri.replace("gun_sil_", "", 1)
        with DOSYA_KILIDI:
            ajanda = veri_yukle(AJANDA_FILE, {})
            silindi = tarih in ajanda
            if silindi:
                del ajanda[tarih]
                veri_kaydet(AJANDA_FILE, ajanda)

        if silindi:
            bot.answer_callback_query(call.id, f"🗑️ {tarih} kaydı silindi!")
            guvenli_mesaj_duzenle(
                f"🗑️ **{tarih}** tarihli ajanda kaydı arşivden tamamen silindi.",
                call.message.chat.id,
                call.message.message_id
            )
        else:
            bot.answer_callback_query(call.id, "Bu tarih zaten silinmiş.")

    # 6. Alarm Silme
    elif veri.startswith("alarm_sil_"):
        indeks = int(veri.split("_")[-1])
        with DOSYA_KILIDI:
            alarmlar = veri_yukle(ALARMLAR_FILE, [])
            if not (0 <= indeks < len(alarmlar)):
                bot.answer_callback_query(call.id, "⚠️ Bu alarm artık listede değil.")
                return
            silinen = alarmlar.pop(indeks)
            veri_kaydet(ALARMLAR_FILE, alarmlar)

        bot.answer_callback_query(call.id, f"🗑️ Alarm silindi: {silinen['saat']}")
        yeni_metin, yeni_markup = alarm_listesi_gorunumu()
        guvenli_mesaj_duzenle(yeni_metin, call.message.chat.id, call.message.message_id, yeni_markup)

    # 7. Alarm Erteleme (Snooze - 10 Dakika)
    elif veri.startswith("ertele_"):
        mesaj_metni = veri.replace("ertele_", "", 1)
        yeni_saat = (datetime.now() + timedelta(minutes=10)).strftime("%H:%M")

        with DOSYA_KILIDI:
            alarmlar = veri_yukle(ALARMLAR_FILE, [])
            alarmlar.append({
                "chat_id": call.message.chat.id,
                "saat": yeni_saat,
                "gorev": f"(Ertelendi) {mesaj_metni}",
                "tek_sefer": True,
                "son_tetiklenme": ""
            })
            veri_kaydet(ALARMLAR_FILE, alarmlar)

        bot.answer_callback_query(call.id, f"⏰ {yeni_saat} saatine ertelendi!")
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except ApiTelegramException:
            pass


# --- ARKA PLAN ZAMANLAYICI DÖNGÜSÜ ---

def arka_plan_dongusu():
    son_kontrol_gunu = ""

    while True:
        try:
            simdi = datetime.now()
            su_an_saat = simdi.strftime("%H:%M")
            bugun = simdi.strftime("%Y-%m-%d")

            # Disk I/O tasarrufu: Yeni gün sayfasını yalnızca tarih değiştiğinde oluştur
            if son_kontrol_gunu != bugun:
                gun_sayfasini_getir(bugun)
                son_kontrol_gunu = bugun

            # 1. Günlük Yoklama Kontrolleri (08:00, 12:00, 18:00)
            with DOSYA_KILIDI:
                ayarlar = veri_yukle(AYARLAR_FILE, VARSAYILAN_AYARLAR)
                chat_id = ayarlar.get("chat_id")
                ayar_degisti = False

                if chat_id:
                    yoklamalar = [
                        ("sabah_ozet", "son_sabah_tarih", f"☀️ Günaydın! Bugünün Ajandası ({bugun})"),
                        ("ogle_ozet", "son_ogle_tarih", f"🌤️ Öğle Yoklaması ({bugun})"),
                        ("aksam_ozet", "son_aksam_tarih", f"🌙 Akşam Özeti ({bugun})")
                    ]
                    for saat_anahtari, tarih_anahtari, baslik in yoklamalar:
                        hedef_saat = ayarlar.get(saat_anahtari)
                        if hedef_saat and su_an_saat == hedef_saat and ayarlar.get(tarih_anahtari) != bugun:
                            bot.send_message(chat_id, gun_ozeti_olustur(bugun, baslik), parse_mode="Markdown")
                            ayarlar[tarih_anahtari] = bugun
                            ayar_degisti = True

                if ayar_degisti:
                    veri_kaydet(AYARLAR_FILE, ayarlar)

            # 2. Alarm Kontrolü
            with DOSYA_KILIDI:
                alarmlar = veri_yukle(ALARMLAR_FILE, [])
                if alarmlar:
                    alarm_degisti = False
                    kalan_alarmlar = []

                    for alarm in alarmlar:
                        if alarm["saat"] == su_an_saat and alarm.get("son_tetiklenme") != bugun:
                            try:
                                ertele_markup = types.InlineKeyboardMarkup()
                                ertele_markup.add(
                                    types.InlineKeyboardButton("⏰ 10 Dk Ertele", callback_data=f"ertele_{alarm['gorev'][:30]}")
                                )
                                bot.send_message(
                                    alarm["chat_id"],
                                    f"🔔 **HATIRLATMA ({alarm['saat']})**\n\n{alarm['gorev']}",
                                    parse_mode="Markdown",
                                    reply_markup=ertele_markup
                                )
                                alarm["son_tetiklenme"] = bugun
                                alarm_degisti = True

                                if not alarm.get("tek_sefer"):
                                    kalan_alarmlar.append(alarm)
                            except Exception as e:
                                print(f"Alarm gönderme hatası: {e}")
                                kalan_alarmlar.append(alarm)
                        else:
                            kalan_alarmlar.append(alarm)

                    if alarm_degisti:
                        veri_kaydet(ALARMLAR_FILE, kalan_alarmlar)

        except Exception as e:
            print(f"Arka plan zamanlayıcı hatası: {e}")

        # Her dakikanın başına hizalı ve CPU dostu uyku
        kalan_saniye = max(5, 60 - datetime.now().second)
        time.sleep(min(kalan_saniye, 20))


if __name__ == "__main__":
    print("Dijital ajanda botu optimize edilmiş modda başlatıldı...")
    zamanlayici_thread = threading.Thread(target=arka_plan_dongusu, daemon=True)
    zamanlayici_thread.start()

    bekleme = 3
    while True:
        try:
            bot.infinity_polling(timeout=20, long_polling_timeout=10)
        except Exception as e:
            print(f"Bağlantı kesildi ({e}), {bekleme} sn sonra yeniden bağlanılıyor...")
            time.sleep(bekleme)
            bekleme = min(bekleme * 2, 60)