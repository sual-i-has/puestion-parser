"""Test icin iki sutunlu sahte sinav PDF'i uretir (vektor sekil + denklem dahil)."""

import pymupdf

PAGE_W, PAGE_H = 595, 842  # A4 punto
MARGIN = 40
COL_GAP = 20
COL_W = (PAGE_W - 2 * MARGIN - COL_GAP) / 2

doc = pymupdf.open()
page = doc.new_page(width=PAGE_W, height=PAGE_H)

# sutun ayirici cizgi
mid = PAGE_W / 2
page.draw_line((mid, MARGIN), (mid, PAGE_H - MARGIN), width=0.5)

x_left = MARGIN
x_right = mid + COL_GAP / 2


def put(x, y, text, size=10, w=COL_W):
    rect = pymupdf.Rect(x, y, x + w, y + 200)
    page.insert_textbox(rect, text, fontsize=size, fontname="helv")


# --- Sol sutun: soru 1 (denklemli) ---
put(x_left, 60, "1. f(x) = x2 + 3x - 4 fonksiyonunun x = 2 noktasindaki turevi kactir?")
put(x_left, 110, "A) 5      B) 6      C) 7      D) 8      E) 9")

# --- Sol sutun: soru 2 (vektor sekilli geometri) ---
put(x_left, 160, "2. Yukaridaki verilenlere gore, ABC ucgeninde |AB| = 6 cm ve "
                 "|BC| = 8 cm ise |AC| kac cm'dir?")
# ucgen cizimi (vektor!)
tri_y = 230
p1 = (x_left + 40, tri_y + 80)
p2 = (x_left + 180, tri_y + 80)
p3 = (x_left + 110, tri_y)
page.draw_line(p1, p2, width=1)
page.draw_line(p2, p3, width=1)
page.draw_line(p3, p1, width=1)
page.insert_text((x_left + 105, tri_y - 6), "A", fontsize=9)
page.insert_text((x_left + 28, tri_y + 92), "B", fontsize=9)
page.insert_text((x_left + 184, tri_y + 92), "C", fontsize=9)
put(x_left, tri_y + 110, "A) 8      B) 10      C) 12      D) 14      E) 16")

# --- Sag sutun: ortak paragraf + 2 soru ---
put(x_right, 60, "3-4. sorulari asagidaki parcaya gore cevaplayiniz.")
put(x_right, 85, "Anadolu'nun kadim topraklarinda yesermis olan halk edebiyati, "
                 "sozlu gelenegin en guclu tasiyicisi olmustur. Asik tarzi siir "
                 "gelenegi, kusaktan kusaga aktarilarak gunumuze ulasmistir.")
put(x_right, 160, "3. Parcaya gore halk edebiyatinin en onemli ozelligi asagidakilerden "
                  "hangisidir?")
put(x_right, 205, "A) Yazili olmasi\nB) Sozlu gelenege dayanmasi\nC) Divan siirinden "
                  "etkilenmesi\nD) Bati kaynakli olmasi\nE) Sadece saraylarda okunmasi")
put(x_right, 300, "4. Parcada gecen \"kadim\" sozcugunun anlami asagidakilerden "
                  "hangisidir?")
put(x_right, 345, "A) Yeni\nB) Uzak\nC) Eski\nD) Genis\nE) Verimli")

# altbilgi (gurultu)
page.insert_text((PAGE_W / 2 - 60, PAGE_H - 25), "Diger sayfaya geciniz.", fontsize=8)
page.insert_text((PAGE_W - 60, PAGE_H - 25), "Sayfa 1", fontsize=8)

doc.save("sample/ornek_sinav.pdf")
print("sample/ornek_sinav.pdf olusturuldu")
