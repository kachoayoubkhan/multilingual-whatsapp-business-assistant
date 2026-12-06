"""Deterministic currency evidence and unit dimensions; no script-to-currency inference."""

import re
import unicodedata

ISO_CURRENCIES = set(
    (
        "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB "
        "BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP "
        "CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ "
        "GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW "
        "KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR "
        "MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN "
        "PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN "
        "SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW "
        "UZS VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD XCD XDR XOF XPD XPF "
        "XPT XSU XTS XUA XXX YER ZAR ZMW ZWG ZWL"
    ).split()
)


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def canonical_unit(value):
    value = normalized(value)
    groups = {
        "kg": {
            "kg",
            "kgs",
            "k.g.",
            "kilo",
            "kilos",
            "kilogram",
            "kilograms",
            "کلو",
            "کلوگرام",
            "کلو گرام",
            "किलो",
            "किलोग्राम",
            "किलो ग्राम",
        },
        "g": {"g", "gram", "grams", "گرام", "ग्राम"},
        "item": {"item", "items", "piece", "pieces", "عدد", "adad", "पीस"},
        "litre": {"l", "liter", "litre", "liters", "litres", "لیٹر", "लीटर"},
    }
    return next((unit for unit, aliases in groups.items() if value in aliases), value)


def currency_evidence(text, tenant_currency, proposed=None):
    # "rupees/rupay/روپے/रुपये/Rs" alone is ambiguous, never evidence of INR or PKR.
    names = {
        "PKR": r"pakistani\s+rupees?|pakistan\s+rupees?|پاکستانی\s+روپ|पाकिस्तानी\s+रुप",
        "INR": r"indian\s+rupees?|بھارتی\s+روپ|ہندوستانی\s+روپ|भारतीय\s+रुप|इंडियन\s+रुप|₹",
        "USD": r"us\s+dollars?|american\s+dollars?|امریکی\s+ڈالر|अमेरिकी\s+डॉलर|\bus\$",
        "EUR": r"\beuros?\b|یورو|यूरो|€",
        "GBP": r"british\s+pounds?|برطانوی\s+پاؤنڈ|ब्रिटिश\s+पाउंड|£",
        "AED": r"uae\s+dirhams?|اماراتی\s+درہم",
        "SAR": r"saudi\s+riyals?|سعودی\s+ریال",
        "JPY": r"\byen\b|円|\bین\b|येन",
        "CNY": r"\byuan\b|\brenminbi\b|یوآن|युआन",
        "CAD": r"canadian\s+dollars?|کینیڈین\s+ڈالر|कैनेडियन\s+डॉलर",
        "AUD": r"australian\s+dollars?|آسٹریلوی\s+ڈالر|ऑस्ट्रेलियाई\s+डॉलर",
        "CHF": r"swiss\s+francs?|سوئس\s+فرانک",
    }
    codes = ISO_CURRENCIES | {tenant_currency}
    if proposed:
        codes.add(proposed)
    found = {
        code
        for code in codes
        if re.search(rf"(?<![\w]){re.escape(code)}(?![\w])", text, re.I if code in names else 0)
    }
    found.update(code for code, pattern in names.items() if re.search(pattern, text, re.I))
    return {
        "tenant_currency": tenant_currency,
        "explicit_currencies": sorted(found),
        "conflict": bool(found - {tenant_currency}),
        "model_currency": proposed,
        "effective_currency": tenant_currency,
        "source": "explicit_text" if found else "tenant_configuration",
    }
