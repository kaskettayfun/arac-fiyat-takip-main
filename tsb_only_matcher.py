from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re

from smartiq_matcher import normalize


ROOT = Path(__file__).resolve().parent
DEFAULT_MAPPINGS = ROOT / "data" / "catalog" / "confirmed_tsb_only_mappings.json"
DEFAULT_KASKO_CATALOG = ROOT / "data" / "catalog" / "kasko_tsb_202608.json"
NO_TSB_STATUS = "TSB_KATALOGUNDA_YOK"

BRAND_ALIASES = {
    "renault oyak": "renault",
    "kgmobility": "kgm",
    "mercedes": "mercedes benz",
    "tofas fiat": "fiat",
    "otoyol iveco fiat": "fiat",
    "volvo tr": "volvo",
}

GENERIC_STOPWORDS = {
    "yeni", "new", "fl", "pi", "gsr", "e", "call", "ecall",
    "hp", "ps", "bg", "kw", "lt", "l", "ileri", "vites", "motor", "model",
    "benzin", "petrol", "dizel", "diesel", "elektrik", "elektrikli", "electric",
    "manuel", "manual", "otomatik", "automatic", "auto", "oto",
    "suv", "otomobil", "arac", "bluelink", "s4", "e6e", "bis", "e6",
    "onden", "ceker", "arkadan", "iter", "cift", "teker", "upgrade",
}

MODEL_ANCHOR_SKIP = {
    "yeni", "new", "suv", "sedan", "hatchback", "hb", "hibrit", "hybrid",
    "elektrik", "elektrikli", "electric", "ev", "phev", "mhev", "ehev",
    "4x4", "4x2", "awd", "fwd", "rwd", "van", "combi", "kombi", "cargo",
    "kamyonet", "minibus", "panelvan", "pikap", "8", "1", "5", "4", "2",
}

TOKEN_SYNONYMS = {
    "hibrit": "hybrid",
    "hibrid": "hybrid",
    "mjet": "multijet",
    "multijet3": "multijet",
    "multijet4": "multijet",
    "bhdi": "bluehdi",
    "bluhdi": "bluehdi",
    "knet": "kamyonet",
    "kombi": "combi",
    "std": "standart",
    "edt": "edition",
    "pl": "plus",
    "tit": "titanium",
    "lim": "limited",
    "mt5": "mt",
    "mt6": "mt",
    "6mt": "mt",
    "bvm6": "mt",
    "at6": "at",
    "at8": "at",
    "8at": "at",
    "9at": "at",
    "10at": "at",
    "edct6": "edct",
}

FUEL_MARKERS = {
    "electric": {"elektrik", "elektrikli", "electric", "elettrica", "bev", "ev", "kwh"},
    "phev": {"phev", "plugin", "ehybrid", "recharge"},
    "hybrid": {"hybrid", "hibrit", "hibrid", "mhev", "hev", "ehev", "ibrida", "etech", "mild"},
    "diesel": {"dizel", "diesel", "bluehdi", "bhdi", "bluhdi", "multijet", "mjet", "tdi", "dci", "crdi", "ecoblue", "d4d"},
    "lpg": {"lpg", "ecog"},
    "petrol": {"benzin", "petrol", "tsi", "tfsi", "tce", "puretech", "ecoboost", "tgdi", "mpi", "digt"},
}

GEAR_MARKERS = {
    "manual": {"manuel", "manual", "mt", "mt5", "mt6", "6mt", "bvm6"},
    "automatic": {
        "otomatik", "automatic", "auto", "oto", "at", "at6", "at8", "8at", "9at", "10at",
        "dct", "edct", "edct6", "edcs6", "dsg", "edc", "cvt", "ecvt", "eat8", "eag9", "eag8",
        "tiptronic", "stronic", "amt", "multidrive", "1speed",
    },
}

DRIVE_MARKERS = {
    "awd": {"awd", "4x4", "4wd", "quattro", "4motion", "4m", "xdrive", "4matic", "allgrip"},
    "2wd": {"4x2", "2wd", "fwd", "rwd", "sdrive", "onden", "arkadan"},
}

STRICT_DISCRIMINATOR_TOKENS = (
    "sportback", "avant", "touring", "combi", "combimix", "cabrio",
    "ambulans", "okul", "personel", "frigo", "karavan", "black", "polestar", "gsr2c",
)


@dataclass(frozen=True)
class TSBMatch:
    tsb_kodu: int | None
    status: str
    model: str
    model_yili: int | None


def _catalog_brand(value: object) -> str:
    name = normalize(value)
    return BRAND_ALIASES.get(name, name)


def canonical_identity(record) -> tuple[str, int | None]:
    model = record.Model
    year = record.Model_Yili
    if record.Marka in {"Nissan", "BYD"} and year is None:
        year = datetime.now().year
    if (
        record.Marka == "Nissan"
        and "primastar" not in normalize(record.Model)
        and (
            re.search(r"\bL[12]\b", record.Versiyon_Paket, re.I)
            or re.match(r"^EV\s+(?:Designpack|Platinum)", record.Versiyon_Paket, re.I)
        )
    ):
        model = "Townstar"
    return model, year


def canonical_version(model: str, version: str) -> str:
    """Excel'deki `Model - Versiyon` ile kaynaktaki ham versiyonu aynı kimliğe indirger."""
    model_key = normalize(model)
    version_key = normalize(version)
    if model_key and version_key.startswith(model_key):
        version_key = version_key[len(model_key):].strip()
    return version_key


def relaxed_version(model: str, version: str) -> str:
    """Donanım/motor kimliğini değiştirmeyen parantez içi pazarlama eklerini sadeleştirir."""
    base = canonical_version(model, version)
    cleaned = re.sub(
        r"\b(?:bluelink|onden ceker|cift teker|500ed cift teker|s4)\b",
        " ",
        base,
    )
    return " ".join(cleaned.split())


def _extract_displacements(raw_text: str) -> set[str]:
    text = str(raw_text or "").replace(",", ".")
    return set(re.findall(r"\b([0-5]\.[0-9])\b", text))


def _extract_powers(raw_text: str) -> tuple[set[int], set[int]]:
    text = str(raw_text or "").replace(",", ".")
    hps: set[int] = set()
    kws: set[int] = set()
    for match in re.finditer(r"\b(\d{2,3})\s*(?:hp|ps|bg)\b", text, re.I):
        val = int(match.group(1))
        if 40 <= val <= 900:
            hps.add(val)
    for match in re.finditer(r"\b(\d{2,3})(?:\.\d+)?\s*kw\b", text, re.I):
        val = int(match.group(1))
        if 30 <= val <= 700:
            kws.add(val)
    return hps, kws


def _classify_fuel(raw_text: str) -> str | None:
    norm = normalize(raw_text)
    compact = norm.replace(" ", "")
    words = set(norm.split())
    if "plugin" in compact or "ehybrid" in compact or "phev" in words or "recharge" in words:
        return "phev"
    if words & FUEL_MARKERS["hybrid"] or "ehev" in compact or "etech" in compact:
        return "hybrid"
    if (words & {"elektrik", "elektrikli", "electric"}) and (words & {"benzin", "petrol"}):
        return "hybrid"
    if words & FUEL_MARKERS["lpg"] or "ecog" in compact:
        return "lpg"
    if words & FUEL_MARKERS["diesel"] or "bluehdi" in compact or "multijet" in compact or "ecoblue" in compact:
        return "diesel"
    if words & FUEL_MARKERS["electric"] or "kwh" in compact:
        return "electric"
    if words & FUEL_MARKERS["petrol"]:
        return "petrol"
    return None


def _classify_gear(raw_text: str) -> str | None:
    norm = normalize(raw_text)
    compact = norm.replace(" ", "")
    words = set(norm.split())
    if "m t" in norm:
        words.add("mt")
    if "a t" in norm:
        words.add("at")
    if words & GEAR_MARKERS["automatic"] or any(
        marker in compact for marker in ("edct", "edcs", "eat8", "stronic", "tiptronic", "ecvt")
    ):
        return "automatic"
    if words & GEAR_MARKERS["manual"]:
        return "manual"
    return None


def _classify_drive(raw_text: str) -> str | None:
    words = set(normalize(raw_text).split())
    if words & DRIVE_MARKERS["awd"]:
        return "awd"
    if words & DRIVE_MARKERS["2wd"]:
        return "2wd"
    return None


def _informative_tokens(raw_text: str, brand: str) -> set[str]:
    norm = normalize(raw_text)
    norm = re.sub(r"\bm t\b", "mt", norm)
    norm = re.sub(r"\ba t\b", "at", norm)
    norm = re.sub(r"\be cvt\b", "ecvt", norm)
    norm = re.sub(r"\be dct\b", "edct", norm)
    norm = re.sub(r"\bb hdi\b", "bluehdi", norm)
    norm = re.sub(r"\bb dci\b", "dci", norm)
    brand_words = set(normalize(brand).split())
    out: set[str] = set()
    for tok in norm.split():
        tok = TOKEN_SYNONYMS.get(tok, tok)
        if tok in GENERIC_STOPWORDS or tok in brand_words:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        out.add(tok)
    return out


def _core_model_tokens(model: str, brand: str) -> list[str]:
    brand_words = set(normalize(brand).split())
    return [
        tok for tok in normalize(model).split()
        if tok not in brand_words and tok not in MODEL_ANCHOR_SKIP
    ]


class TSBOnlyMatcher:
    def __init__(
        self,
        mapping_path: Path = DEFAULT_MAPPINGS,
        kasko_catalog_path: Path | None = DEFAULT_KASKO_CATALOG,
    ):
        payload = json.loads(mapping_path.read_text(encoding="utf-8"))
        self.by_key = {}
        self.by_identity = {}
        self.by_relaxed_identity: dict[tuple, int | None] = {}
        for row in payload.get("records", []):
            if row.get("Karar") != "KESİN":
                continue
            key = (
                normalize(row["Marka"]), normalize(row["Model"]), canonical_version(row["Model"], row["Versiyon"]),
                row["Model_Yili"], row.get("Kaynak_URL", ""),
            )
            if key in self.by_key:
                raise RuntimeError(f"Mükerrer TSB eşleşme anahtarı: {key}")
            tsb_code = int(row["TSB_Kodu"])
            self.by_key[key] = tsb_code
            identity = key[:4]
            previous = self.by_identity.get(identity)
            if previous is not None and previous != tsb_code:
                raise RuntimeError(f"Çelişkili TSB eşleşme kimliği: {identity}")
            self.by_identity[identity] = tsb_code

            relaxed_id = (
                normalize(row["Marka"]),
                normalize(row["Model"]),
                relaxed_version(row["Model"], row["Versiyon"]),
                row["Model_Yili"],
            )
            if relaxed_id in self.by_relaxed_identity and self.by_relaxed_identity[relaxed_id] != tsb_code:
                self.by_relaxed_identity[relaxed_id] = None
            else:
                self.by_relaxed_identity[relaxed_id] = tsb_code

        self.kasko_by_brand_year: dict[tuple[str, int], list[dict]] = {}
        if kasko_catalog_path is not None and kasko_catalog_path.exists():
            kasko_payload = json.loads(kasko_catalog_path.read_text(encoding="utf-8"))
            for row in kasko_payload.get("records", []):
                if row.get("TSB_Kodu") and row.get("Model_Yili"):
                    self.kasko_by_brand_year.setdefault(
                        (_catalog_brand(row["Marka"]), int(row["Model_Yili"])),
                        [],
                    ).append(row)

    def _match_from_kasko_catalog(
        self,
        brand: str,
        model: str,
        version: str,
        year: int | None,
        list_price: int | None,
    ) -> int | None:
        """Yeni eklenen modeller için güncel TSB kasko kataloğunda sıfır-tahminli katı eşleşme arar."""
        if year is None:
            return None
        candidates = self.kasko_by_brand_year.get((_catalog_brand(brand), int(year)), [])
        if not candidates:
            return None

        anchor_tokens = _core_model_tokens(model, brand)
        if not anchor_tokens:
            return None

        rec_full = f"{model} {version}".strip()
        rec_tokens = _informative_tokens(rec_full, brand)
        if not rec_tokens:
            return None
        rec_norm = normalize(rec_full)
        rec_words = set(rec_norm.split())
        rec_fuel = _classify_fuel(rec_full)
        rec_gear = _classify_gear(rec_full)
        rec_drive = _classify_drive(rec_full)
        rec_disp = _extract_displacements(rec_full)
        rec_hps, rec_kws = _extract_powers(rec_full)
        anchor_compact = "".join(anchor_tokens)

        scored: list[tuple[float, bool, float, float, int]] = []
        for cand in candidates:
            tip = str(cand.get("Tip_Adi") or "")
            tip_norm = normalize(tip)
            tip_compact = tip_norm.replace(" ", "")
            tip_words = set(tip_norm.split())

            # 1. Model ailesi zorunlu eşleşmesi
            if not (
                all(tok in tip_words or (len(tok) >= 3 and tok in tip_compact) for tok in anchor_tokens)
                or (len(anchor_compact) >= 3 and anchor_compact in tip_compact)
            ):
                continue

            # 2. Yakıt tipi çelişkisizliği
            cand_fuel = _classify_fuel(tip)
            if rec_fuel == "phev" and cand_fuel != "phev":
                continue
            if cand_fuel == "phev" and rec_fuel not in ("phev", "hybrid", None):
                continue
            if rec_fuel == "electric" and cand_fuel not in ("electric", None):
                continue
            if cand_fuel == "electric" and rec_fuel not in ("electric", None):
                continue
            if rec_fuel == "diesel" and cand_fuel in ("petrol", "electric", "lpg"):
                continue
            if cand_fuel == "diesel" and rec_fuel in ("petrol", "electric", "lpg"):
                continue

            # 3. Şanzıman çelişkisizliği
            cand_gear = _classify_gear(tip)
            if rec_gear and cand_gear and rec_gear != cand_gear:
                continue
            if rec_gear == "automatic" and cand_gear is None and rec_fuel not in ("electric", "hybrid", "phev"):
                continue
            if cand_gear == "automatic" and rec_gear == "manual":
                continue

            # 4. Çekiş tipi çelişkisizliği
            cand_drive = _classify_drive(tip)
            if rec_drive == "awd" and cand_drive != "awd":
                continue
            if cand_drive == "awd" and rec_drive != "awd":
                continue

            # 5. Gövde / özel donanım ayrıştırıcıları
            conflict = False
            for btok in STRICT_DISCRIMINATOR_TOKENS:
                if btok == "combi":
                    in_rec = bool({"combi", "kombi"} & rec_words)
                    in_cand = bool({"combi", "kombi"} & tip_words)
                elif btok == "black":
                    in_rec = "black" in rec_norm
                    in_cand = "black" in tip_norm
                else:
                    in_rec = btok in rec_words
                    in_cand = btok in tip_words
                if in_rec != in_cand:
                    conflict = True
                    break
            if conflict:
                continue

            # 6. Motor hacmi ve güç çelişkisizliği
            cand_disp = _extract_displacements(tip)
            if rec_disp and cand_disp and not (rec_disp & cand_disp):
                continue

            cand_hps, cand_kws = _extract_powers(tip)
            if rec_hps and cand_hps and not any(abs(a - b) <= 3 for a in rec_hps for b in cand_hps):
                continue
            if rec_kws and cand_kws and not any(abs(a - b) <= 3 for a in rec_kws for b in cand_kws):
                continue

            # 7. Kasko değeri tutarlılık sınırı ve birebir fiyat teyidi
            kasko_val = cand.get("Kasko_Degeri_TL")
            exact_price = False
            if isinstance(list_price, int) and list_price > 0 and isinstance(kasko_val, int) and kasko_val > 0:
                if abs(list_price - kasko_val) / max(list_price, kasko_val) > 0.35:
                    continue
                exact_price = (list_price == kasko_val)

            # 8. Anlamlı kelime örtüşmesi
            cand_tokens = _informative_tokens(tip, brand)
            if not cand_tokens:
                continue
            inter = rec_tokens & cand_tokens
            cand_cov = len(inter) / len(cand_tokens)
            rec_cov = len(inter) / len(rec_tokens)
            f1 = (2 * cand_cov * rec_cov / (cand_cov + rec_cov)) if (cand_cov + rec_cov) > 0 else 0.0
            score = f1 + (0.15 if exact_price else 0.0)
            scored.append((score, exact_price, cand_cov, f1, int(cand["TSB_Kodu"])))

        if not scored:
            return None

        scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
        best_score, best_exact, best_cov, best_f1, best_tsb = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else 0.0
        second_exact = scored[1][1] if len(scored) > 1 else False
        margin = best_score - second_score

        if best_exact and not second_exact and best_cov >= 0.65 and best_f1 >= 0.55:
            return best_tsb
        if best_cov >= 0.78 and best_f1 >= 0.72 and (len(scored) == 1 or margin >= 0.08):
            return best_tsb
        return None

    def match(self, record) -> TSBMatch:
        model, year = canonical_identity(record)
        key = (normalize(record.Marka), normalize(model), canonical_version(model, record.Versiyon_Paket), year, record.Kaynak_URL)
        tsb = self.by_key.get(key) or self.by_identity.get(key[:4])
        if tsb is None:
            relaxed_id = (normalize(record.Marka), normalize(model), relaxed_version(model, record.Versiyon_Paket), year)
            tsb = self.by_relaxed_identity.get(relaxed_id)
        if tsb is None:
            list_price = getattr(record, "Liste_Fiyati_TL", None)
            tsb = self._match_from_kasko_catalog(record.Marka, model, record.Versiyon_Paket, year, list_price)
        return TSBMatch(tsb, "KESİN" if tsb else NO_TSB_STATUS, model, year)
