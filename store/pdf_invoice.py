"""
Générateur de factures PDF haute couture ETSLE (PDF 1.4 natif, zéro dépendance externe).
Compatible Windows/Linux, encodage WinAnsi (accents français complets), mise en page A4.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Mapping, Any


PAGE_W = 595.28  # A4 width in pt
PAGE_H = 841.89  # A4 height in pt


def _fmt_fcfa(amount: int) -> str:
    return f"{int(amount or 0):,}".replace(",", " ") + " FCFA"


def _pdf_escape(text: str) -> str:
    """Encode a Unicode string to WinAnsi (cp1252) and escape PDF literal parens."""
    clean = (text or "").replace("\r", " ").replace("\n", " ").strip()
    # Replace characters not representable in cp1252
    clean = (
        clean.replace("\u202f", " ")
        .replace("\u00a0", " ")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    raw = clean.encode("cp1252", errors="replace")
    out = bytearray()
    for b in raw:
        if b in (ord("\\"), ord("("), ord(")")):
            out.append(ord("\\"))
            out.append(b)
        elif b >= 128:
            out.extend(f"\\{b:03o}".encode("ascii"))
        else:
            out.append(b)
    return out.decode("ascii")


def _wrap_text(text: str, max_chars: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


class _SimpleA4Canvas:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def rect_fill(self, x: float, y: float, w: float, h: float, r: float, g: float, b: float) -> None:
        self.ops.append(f"{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y:.2f} {w:.2f} {h:.2f} re f")

    def line(self, x1: float, y1: float, x2: float, y2: float, r: float, g: float, b: float, lw: float = 0.6) -> None:
        self.ops.append(
            f"{lw:.2f} w {r:.3f} {g:.3f} {b:.3f} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S"
        )

    def text(
        self,
        x: float,
        y: float,
        value: str,
        size: float = 10,
        bold: bool = False,
        r: float = 0.05,
        g: float = 0.05,
        b: float = 0.05,
    ) -> None:
        font = "F2" if bold else "F1"
        esc = _pdf_escape(value)
        self.ops.append(
            f"BT /{font} {size:.1f} Tf {r:.3f} {g:.3f} {b:.3f} rg 1 0 0 1 {x:.2f} {y:.2f} Tm ({esc}) Tj ET"
        )

    def text_right(
        self,
        x_right: float,
        y: float,
        value: str,
        size: float = 10,
        bold: bool = False,
        r: float = 0.05,
        g: float = 0.05,
        b: float = 0.05,
    ) -> None:
        # Approximate Helvetica character width (~0.52 * font_size)
        approx_w = len(value or "") * size * (0.54 if bold else 0.50)
        self.text(max(40.0, x_right - approx_w), y, value, size=size, bold=bold, r=r, g=g, b=b)

    def build_pdf(self) -> bytes:
        stream_bytes = ("\n".join(self.ops) + "\n").encode("ascii")

        objects: list[bytes] = [
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
            (
                f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
                f"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n"
            ).encode("ascii"),
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n",
            b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>\nendobj\n",
            (
                f"6 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"endstream\nendobj\n"
            ),
        ]

        buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]
        for obj in objects:
            offsets.append(len(buf))
            buf.extend(obj)

        xref_pos = len(buf)
        buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        buf.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

        buf.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_pos}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(buf)


def generate_order_invoice_pdf(
    *,
    order: Mapping[str, Any],
    items: Iterable[Mapping[str, Any]],
    company: Mapping[str, Any],
) -> bytes:
    """Génère le PDF A4 officiel d'une facture ETSLE."""
    c = _SimpleA4Canvas()

    # Palette ETSLE
    obs = (0.031, 0.031, 0.031)       # #080808
    gold = (0.604, 0.510, 0.325)      # #9A8253
    muted = (0.420, 0.412, 0.392)     # #6B6964
    ivory = (0.980, 0.976, 0.961)     # #FAF9F5
    border = (0.898, 0.886, 0.855)    # #E5E2DA
    white = (1.0, 1.0, 1.0)

    # Fond crème subtil en haut
    c.rect_fill(0, PAGE_H - 122, PAGE_W, 122, *obs)
    c.rect_fill(0, PAGE_H - 125, PAGE_W, 3, *gold)

    # En-tête Maison ETSLE
    company_name = str(company.get("company_name") or "ETSLE").upper()
    tagline = str(company.get("tagline") or "MAISON DE MODE — ABIDJAN")
    c.text(42, PAGE_H - 52, company_name, size=24, bold=True, r=white[0], g=white[1], b=white[2])
    c.text(42, PAGE_H - 70, tagline.upper()[:65], size=8, bold=False, r=gold[0], g=gold[1], b=gold[2])
    c.text(
        42,
        PAGE_H - 90,
        str(company.get("short_address") or "Cocody Riviera, Abidjan, Côte d'Ivoire"),
        size=8.5,
        r=0.82,
        g=0.81,
        b=0.78,
    )
    c.text(
        42,
        PAGE_H - 104,
        f"{company.get('contact_email') or 'conciergerie@etsle.ci'}  |  {company.get('phone_display') or '+225 07 00 00 00 00'}",
        size=8.5,
        r=0.82,
        g=0.81,
        b=0.78,
    )

    # Bloc Facture à droite dans le bandeau
    order_number = str(order.get("order_number") or "ETSLE-ORDER")
    created_raw = str(order.get("created_at") or "")
    try:
        dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
        date_str = dt.strftime("%d/%m/%Y à %H:%M")
    except Exception:
        date_str = created_raw[:16] or datetime.now().strftime("%d/%m/%Y")

    c.text_right(PAGE_W - 42, PAGE_H - 48, "FACTURE OFFICIELLE", size=11, bold=True, r=gold[0], g=gold[1], b=gold[2])
    c.text_right(PAGE_W - 42, PAGE_H - 68, f"N° {order_number}", size=13, bold=True, r=white[0], g=white[1], b=white[2])
    c.text_right(PAGE_W - 42, PAGE_H - 86, f"Émise le : {date_str}", size=8.5, r=0.82, g=0.81, b=0.78)
    c.text_right(
        PAGE_W - 42,
        PAGE_H - 102,
        f"Statut : {order.get('status', 'CONFIRMED')}  |  Paiement : {order.get('payment_status', 'PAID')}",
        size=8.5,
        r=0.82,
        g=0.81,
        b=0.78,
    )

    # Bloc Client & Livraison
    y = PAGE_H - 155
    c.rect_fill(42, y - 92, PAGE_W - 84, 96, *ivory)
    c.line(42, y + 4, PAGE_W - 42, y + 4, *border, lw=0.8)
    c.line(42, y - 92, PAGE_W - 42, y - 92, *border, lw=0.8)

    c.text(56, y - 14, "FACTURÉ À", size=8, bold=True, r=gold[0], g=gold[1], b=gold[2])
    c.text(56, y - 30, str(order.get("full_name") or "Client ETSLE"), size=11, bold=True, r=obs[0], g=obs[1], b=obs[2])
    c.text(56, y - 46, str(order.get("email") or ""), size=9, r=muted[0], g=muted[1], b=muted[2])
    c.text(56, y - 60, str(order.get("phone") or ""), size=9, r=muted[0], g=muted[1], b=muted[2])
    pm_raw = str(order.get("payment_method") or "WAVE")
    pm_label = "Paiement à la livraison (COD)" if pm_raw.upper() in {"COD", "CASH_ON_DELIVERY"} else pm_raw
    c.text(
        56,
        y - 76,
        f"Paiement : {pm_label}"
        + (f" (Réf. {order.get('payment_reference')})" if order.get("payment_reference") else ""),
        size=8.5,
        r=muted[0],
        g=muted[1],
        b=muted[2],
    )

    mid_x = 315.0
    c.text(mid_x, y - 14, "LIVRAISON & SUIVI", size=8, bold=True, r=gold[0], g=gold[1], b=gold[2])
    city_line = f"{order.get('commune', '')}, {order.get('city', '')}".strip(", ")
    c.text(mid_x, y - 30, city_line or "Abidjan, Côte d'Ivoire", size=10, bold=True, r=obs[0], g=obs[1], b=obs[2])
    addr_lines = _wrap_text(str(order.get("address") or order.get("address_details") or ""), 40)[:2]
    for idx_a, al in enumerate(addr_lines):
        c.text(mid_x, y - 45 - idx_a * 13, al, size=8.5, r=muted[0], g=muted[1], b=muted[2])
    if order.get("tracking_number"):
        carrier = order.get("carrier_name") or "Coursier ETSLE"
        c.text(
            mid_x,
            y - 76,
            f"Suivi : {carrier} — #{order.get('tracking_number')}",
            size=8.5,
            bold=True,
            r=obs[0],
            g=obs[1],
            b=obs[2],
        )

    # En-tête du tableau d'articles
    y_tbl = y - 120
    c.rect_fill(42, y_tbl - 6, PAGE_W - 84, 24, *obs)
    c.text(52, y_tbl + 2, "PIÈCE / DÉSIGNATION", size=8.5, bold=True, r=white[0], g=white[1], b=white[2])
    c.text(310, y_tbl + 2, "TAILLE / COULEUR", size=8.5, bold=True, r=white[0], g=white[1], b=white[2])
    c.text_right(435, y_tbl + 2, "QTÉ", size=8.5, bold=True, r=white[0], g=white[1], b=white[2])
    c.text_right(PAGE_W - 52, y_tbl + 2, "TOTAL", size=8.5, bold=True, r=white[0], g=white[1], b=white[2])

    cur_y = y_tbl - 24
    for idx, it in enumerate(list(items)[:18]):
        if idx % 2 == 1:
            c.rect_fill(42, cur_y - 7, PAGE_W - 84, 22, *ivory)
        name = str(it.get("product_name") or "Pièce ETSLE")[:46]
        variant = f"{it.get('size', 'U')} / {it.get('color_name', 'Obsidian')}"[:24]
        qty = int(it.get("quantity") or 1)
        line_total = int(it.get("line_total_fcfa") or (int(it.get("unit_price_fcfa") or 0) * qty))

        c.text(52, cur_y, name, size=9, bold=True, r=obs[0], g=obs[1], b=obs[2])
        c.text(310, cur_y, variant, size=8.5, r=muted[0], g=muted[1], b=muted[2])
        c.text_right(435, cur_y, str(qty), size=9, r=obs[0], g=obs[1], b=obs[2])
        c.text_right(PAGE_W - 52, cur_y, _fmt_fcfa(line_total), size=9, bold=True, r=obs[0], g=obs[1], b=obs[2])
        c.line(42, cur_y - 7, PAGE_W - 42, cur_y - 7, *border, lw=0.4)
        cur_y -= 23

    # Bloc Totaux aligné à droite
    tot_y = max(145.0, cur_y - 16)
    box_x = 335.0
    c.rect_fill(box_x, tot_y - 78, PAGE_W - 42 - box_x, 90, *ivory)
    c.line(box_x, tot_y + 12, PAGE_W - 42, tot_y + 12, *border, lw=0.7)

    subtotal = int(order.get("subtotal_fcfa") or 0)
    discount = int(order.get("discount_fcfa") or 0)
    shipping = int(order.get("shipping_fee_fcfa") or 0)
    total = int(order.get("total_fcfa") or 0)

    c.text(box_x + 12, tot_y - 4, "Sous-total", size=9, r=muted[0], g=muted[1], b=muted[2])
    c.text_right(PAGE_W - 52, tot_y - 4, _fmt_fcfa(subtotal), size=9, r=obs[0], g=obs[1], b=obs[2])

    next_y = tot_y - 20
    if discount > 0:
        promo_lbl = f"Remise promo ({order.get('promo_code')})" if order.get("promo_code") else "Remise promo"
        c.text(box_x + 12, next_y, promo_lbl, size=9, r=0.10, g=0.50, b=0.25)
        c.text_right(PAGE_W - 52, next_y, f"-{_fmt_fcfa(discount)}", size=9, bold=True, r=0.10, g=0.50, b=0.25)
        next_y -= 16

    c.text(box_x + 12, next_y, "Livraison", size=9, r=muted[0], g=muted[1], b=muted[2])
    c.text_right(
        PAGE_W - 52,
        next_y,
        "OFFERTE" if shipping == 0 else _fmt_fcfa(shipping),
        size=9,
        r=obs[0],
        g=obs[1],
        b=obs[2],
    )

    c.line(box_x + 12, next_y - 10, PAGE_W - 52, next_y - 10, *gold, lw=1.0)
    c.text(box_x + 12, next_y - 28, "TOTAL TTC", size=11, bold=True, r=obs[0], g=obs[1], b=obs[2])
    c.text_right(PAGE_W - 52, next_y - 28, _fmt_fcfa(total), size=11, bold=True, r=gold[0], g=gold[1], b=gold[2])

    # Note de remerciement & Mentions légales en pied de page
    c.line(42, 74, PAGE_W - 42, 74, *border, lw=0.7)
    c.text(
        42,
        56,
        f"Merci pour votre confiance — Maison {company_name}. Retours & échanges sous 14 jours selon nos CGV.",
        size=8.5,
        bold=True,
        r=obs[0],
        g=obs[1],
        b=obs[2],
    )
    c.text(
        42,
        42,
        f"Document généré électroniquement — {company.get('legal_name') or 'ETSLE SARL'} • {company.get('short_address') or 'Abidjan, Côte d Ivoire'}",
        size=7.5,
        r=muted[0],
        g=muted[1],
        b=muted[2],
    )

    return c.build_pdf()
