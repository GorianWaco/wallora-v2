"""Image-correction defaults, slider groups and named looks.

Neutral values leave a photo unchanged. Presets replace the whole set,
so a look never keeps a leftover from the previous one.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SliderSpec:
    key: str
    label: str
    minimum: float
    maximum: float
    step: float
    default: float
    tooltip: str = ""

    @property
    def digits(self) -> int:
        if self.step >= 1:
            return 0
        if self.step >= 0.1:
            return 1
        return 2


GROUPS: list[tuple[str, str, list[SliderSpec]]] = [
    (
        "Światło",
        "Jasność całego kadru, cienie i jasne partie.",
        [
            SliderSpec("brightness", "Jasność", 0.5, 1.5, 0.01, 1.0),
            SliderSpec("contrast", "Kontrast", 0.5, 1.8, 0.01, 1.0),
            SliderSpec(
                "shadows",
                "Cienie",
                -1.0,
                1.0,
                0.01,
                0.0,
                "W prawo rozjaśnia ciemne partie. Zero ich nie rusza.",
            ),
            SliderSpec(
                "highlights",
                "Światła",
                -1.0,
                1.0,
                0.01,
                0.0,
                "W lewo ściąga przepalone miejsca. Zero ich nie rusza.",
            ),
            SliderSpec(
                "gamma",
                "Gamma",
                0.2,
                3.0,
                0.05,
                1.0,
                "1 zostawia obraz. Niżej środek jest jaśniejszy.",
            ),
        ],
    ),
    (
        "Kolor",
        "Nasycenie, odcień i ciepło barw.",
        [
            SliderSpec("saturation", "Nasycenie", 0.0, 2.0, 0.01, 1.0),
            SliderSpec("hue", "Odcień", -180, 180, 1, 0, "Przesunięcie barwy w stopniach."),
            SliderSpec(
                "temperature",
                "Ciepło barw",
                -80,
                80,
                1,
                0,
                "W lewo chłodniej, w prawo cieplej.",
            ),
        ],
    ),
    (
        "Szczegół",
        "Ostrość, miękkość i przyciemnienie rogów.",
        [
            SliderSpec("sharpness", "Wyostrzenie", 0.0, 2.5, 0.05, 1.0),
            SliderSpec("blur", "Rozmycie", 0.0, 8.0, 0.1, 0.0),
            SliderSpec("vignette", "Winieta", 0.0, 1.0, 0.01, 0.0),
        ],
    ),
    (
        "Krawędzie",
        "Miękka ramka wokół kadru.",
        [
            SliderSpec(
                "edge_blur",
                "Rozmycie krawędzi",
                0.0,
                40.0,
                1,
                0.0,
                "Rozmywa brzeg obrazu, środek zostaje ostry.",
            ),
            SliderSpec(
                "edge_tint",
                "Kolor krawędzi",
                -100,
                100,
                1,
                0,
                "Barwa rozmytej ramki. W lewo chłodna, w prawo ciepła.",
            ),
        ],
    ),
    (
        "Tło po bokach",
        "Działa przy skalowaniu „Dopasuj + rozmyte tło” i „Wyśrodkuj + rozmyte tło”.",
        [
            SliderSpec("bg_blur", "Rozmycie tła", 0.0, 1.0, 0.01, 0.5),
            SliderSpec("bg_expand", "Rozszerzenie tła", 0.0, 0.8, 0.01, 0.0),
            SliderSpec(
                "bg_fade",
                "Miękki styk",
                0.0,
                0.4,
                0.01,
                0.1,
                "Jak szeroko ostry obraz wtapia się w rozmyte boki.",
            ),
        ],
    ),
]

# Full looks. Missing keys stay at the neutral default.
PRESET_OVERRIDES: dict[str, dict[str, float]] = {
    "Oryginał": {},
    "Ciepły": {
        "temperature": 28,
        "saturation": 1.12,
        "contrast": 1.06,
        "highlights": -0.08,
    },
    "Chłodny": {
        "temperature": -26,
        "saturation": 1.05,
        "contrast": 1.04,
        "shadows": 0.08,
    },
    "Kinowy": {
        "contrast": 1.18,
        "saturation": 0.82,
        "vignette": 0.28,
        "gamma": 0.95,
        "temperature": 8,
        "shadows": -0.06,
        "highlights": -0.12,
    },
    "Wyrazisty": {
        "contrast": 1.22,
        "saturation": 1.28,
        "sharpness": 1.35,
        "highlights": -0.10,
        "shadows": 0.12,
    },
    "Miękki": {
        "contrast": 0.90,
        "sharpness": 0.65,
        "saturation": 0.92,
        "blur": 0.3,
        "highlights": 0.06,
    },
    "Nocny": {
        "brightness": 0.82,
        "gamma": 0.88,
        "temperature": -12,
        "vignette": 0.40,
        "saturation": 0.90,
        "shadows": 0.15,
    },
    "Czarno-biały": {
        "saturation": 0.0,
        "contrast": 1.08,
    },
}

BLUR_SCALING = ("fit_blur", "center_blur")


def all_specs() -> list[SliderSpec]:
    specs: list[SliderSpec] = []
    for _title, _desc, rows in GROUPS:
        specs.extend(rows)
    return specs


def neutral() -> dict[str, float]:
    return {spec.key: float(spec.default) for spec in all_specs()}


def coerce(saved: dict | None) -> dict[str, float]:
    """Fill missing keys and drop anything the sliders do not know."""
    out = neutral()
    if not saved:
        return out
    for key in out:
        if key not in saved or saved[key] is None:
            continue
        try:
            out[key] = float(saved[key])
        except (TypeError, ValueError):
            continue
    return out


def preset_values(name: str) -> dict[str, float]:
    out = neutral()
    out.update(PRESET_OVERRIDES.get(name, {}))
    return out


def matching_preset(values: dict) -> str | None:
    current = coerce(values)
    for name in PRESET_OVERRIDES:
        look = preset_values(name)
        if all(abs(current[key] - look[key]) <= 0.011 for key in current):
            return name
    return None
