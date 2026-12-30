import re
from typing import Any

import pytest

from audit_catalog.domain.brand import (
    CONTRASTS,
    DEFAULT_TOKENS,
    MAX_DISPLAY_NAME_LENGTH,
    MAX_FONT_LENGTH,
    MAX_PROBLEMS,
    Brand,
    contrast,
    grouped,
    luminance,
)
from audit_catalog.domain.errors import DomainError, InvalidBrandError
from audit_catalog.domain.rules import MAX_URL_LENGTH
from audit_catalog.domain.shown import shown
from audit_catalog.domain.tenant import TenantId

TENANT = TenantId("tienda-andes")
HTTPS = "https://cdn.example.com/"
IMAGE_RULE = "debe ser una URL https o una ruta del panel, de hasta 500 caracteres"


def brand(**raw: object) -> Brand:
    return Brand.create(TENANT, raw)


def invalid(message: str) -> Any:
    return pytest.raises(InvalidBrandError, match=f"^{re.escape(message)}$")


def test_the_limits_are_the_documented_ones():
    assert issubclass(InvalidBrandError, DomainError)
    limits = (MAX_DISPLAY_NAME_LENGTH, MAX_URL_LENGTH, MAX_FONT_LENGTH, MAX_PROBLEMS)
    assert limits == (60, 500, 200, 10)


# --- Tokens propios y por defecto ---------------------------------------------------------


def test_an_empty_brand_is_the_default_one():
    created = brand()

    assert created.tenant == TENANT
    assert dict(created.own) == {}
    assert created.tokens == DEFAULT_TOKENS


def test_only_the_own_tokens_are_kept_and_the_rest_take_the_default():
    created = brand(
        display_name="Tienda Andes",
        colors={"primary": "#7A1F3D"},
        icons={"set": "rounded"},
        radius="large",
    )

    own = {
        "display_name": "Tienda Andes",
        "colors.primary": "#7A1F3D",
        "icons.set": "rounded",
        "radius": "large",
    }
    assert dict(created.own) == own
    assert created.tokens == {**DEFAULT_TOKENS, **own}


def test_the_tokens_are_read_only():
    with pytest.raises(TypeError):
        brand().tokens["radius"] = "none"  # type: ignore[index]


def test_the_headings_follow_the_font_of_the_tenant():
    text_only = brand(typography={"font_family": "Onest, sans-serif"})
    heading_only = brand(typography={"heading_family": "Fraunces, serif"})

    assert text_only.tokens["typography.heading_family"] == "Onest, sans-serif"
    assert heading_only.tokens["typography.heading_family"] == "Fraunces, serif"
    assert heading_only.tokens["typography.font_family"] == "Inter, system-ui, sans-serif"


def test_a_stored_brand_is_restored_without_measuring_the_contrast():
    restored = Brand.restore(TENANT, {"colors": {"text": "#FFFFFF"}, "radius": "none"})

    assert restored == Brand(TENANT, {"colors.text": "#FFFFFF", "radius": "none"})


def test_restoring_drops_what_the_rules_no_longer_admit():
    raw = {
        "display_name": "Tienda Andes",
        "radius": "enorme",
        "scheme": None,
        "antiguo": "x",
        "colors": {"primary": None, "accent": "#C2410C", "retirado": "#000000"},
        "icons": "x",
    }

    restored = Brand.restore(TENANT, raw)

    assert dict(restored.own) == {"display_name": "Tienda Andes", "colors.accent": "#C2410C"}
    assert restored.tokens["radius"] == "medium"


def test_grouping_like_the_contract():
    tokens = {"radius": "none", "colors.text": "#000000", "icons.set": "sharp", "colors.info": "x"}

    assert grouped(tokens) == {
        "radius": "none",
        "colors": {"text": "#000000", "info": "x"},
        "icons": {"set": "sharp"},
    }


# --- Forma --------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [["radius"], "x", None, 7])
def test_a_brand_must_be_an_object(raw):
    with invalid(f"marca: debe ser un objeto: {raw!r}"):
        Brand.create(TENANT, raw)


def test_a_group_must_be_an_object():
    with invalid("colors: debe ser un objeto: '#FFFFFF'"):
        brand(colors="#FFFFFF")


def test_unknown_tokens_are_rejected_with_their_group():
    raw = {"currency": "CLP", "colors": {"neon": "#FFFFFF"}, "colors.primary": "#000000"}
    with invalid(
        "'currency': token desconocido; colors.'neon': token desconocido; "
        "'colors.primary': token desconocido"
    ):
        Brand.create(TENANT, raw)


def test_every_invalid_token_is_reported_at_once():
    with invalid(
        "display_name: debe ser texto: 7; colors.text: debe ser un color #RRGGBB: 'negro'; "
        "radius: debe ser none, small, medium, large: 'enorme'"
    ):
        brand(display_name=7, colors={"text": "negro", "info": "#1F5FA8"}, radius="enorme")


def test_up_to_ten_problems_are_listed():
    ten = {f"t{index}": 1 for index in range(MAX_PROBLEMS)}
    listed = "; ".join(f"'t{index}': token desconocido" for index in range(MAX_PROBLEMS))

    with invalid(listed):
        Brand.create(TENANT, ten)
    with invalid(f"{listed}; y 1 más"):
        Brand.create(TENANT, {**ten, "otro": 1})


# --- Valores ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "value"),
    [("Tienda Andes", "Tienda Andes"), (" Ñandú & Cía. ", "Ñandú & Cía."), ("x" * 60, "x" * 60)],
)
def test_valid_names(raw, value):
    assert brand(display_name=raw).own["display_name"] == value


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "  ",
        "...",
        "x" * 61,
        "a\nb",
        "a\x00b",
        "a\u202eb",
        "a\ud800",
        "\u200b",
        "\u3164",
        "\u115f\u1160\uffa0",
    ],
)
def test_invalid_names(raw):
    with invalid(f"display_name: debe tener de 1 a 60 caracteres visibles: {shown(raw)}"):
        brand(display_name=raw)


def test_colors_are_stored_in_upper_case():
    assert brand(colors={"primary": "#7a1f3d"}).own["colors.primary"] == "#7A1F3D"


@pytest.mark.parametrize(
    "raw",
    ["#FFF", "7A1F3D", "#7A1F3G", "#7A1F3D80", "red", "", " #7A1F3D", "#7A1F3D\n", "#\uff17A1F3D"],
)
def test_invalid_colors(raw):
    with invalid(f"colors.primary: debe ser un color #RRGGBB: {raw!r}"):
        brand(colors={"primary": raw})


@pytest.mark.parametrize(
    "url",
    [
        "/assets/brand/logo.svg",
        "/",
        "https://cdn.example.com/a/logo.svg?v=2&w=40#x",
        "https://cdn.example.com",
        "https://cdn.example.com?v=1",
        "https://localhost:8443/logo%20nuevo.png",
        HTTPS + "x" * (MAX_URL_LENGTH - len(HTTPS)),
    ],
)
def test_valid_images(url):
    created = brand(icons={"logo": url}, images={"error": url})
    assert (created.own["icons.logo"], created.own["images.error"]) == (url, url)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "logo.svg",
        "http://cdn.example.com/logo.svg",
        "HTTPS://cdn.example.com/logo.svg",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "javascript:alert(1)",
        "//otro.example.com/logo.svg",
        "/\\otro.example.com/logo.svg",
        "/\t/otro.example.com",
        "https://",
        "https:///logo.svg",
        "https://usuario:clave@cdn.example.com/logo.svg",
        "https://cdn.example.com\\@otro.example.com/",
        "https://-cdn.example.com/",
        "https://cdn..example.com/",
        "https://cdn.example.com:/",
        "https://cdn.example.com/logo.svg\n",
        "https://cdn.example.com/a b.svg",
        "https://cdn.example.com/a'b.svg",
        'https://cdn.example.com/a"b.svg',
        "https://cdn.example.com/a)b.svg",
        "https://cdn.example.com/<b>.svg",
        "https://cdn.example.com/ñ.svg",
        HTTPS + "x" * (MAX_URL_LENGTH - len(HTTPS) + 1),
    ],
)
def test_invalid_images(url):
    with invalid(f"icons.logo: {IMAGE_RULE}: {shown(url)}"):
        brand(icons={"logo": url})


@pytest.mark.parametrize(
    "family",
    [
        "Inter",
        "Inter, system-ui, sans-serif",
        "Fraunces,Georgia,serif",
        "Playfair Display, serif",
        "-apple-system, sans-serif",
        "'Source Sans 3', sans-serif",
        '"Source Sans 3"',
        "a" * MAX_FONT_LENGTH,
    ],
)
def test_valid_fonts(family):
    assert brand(typography={"font_family": family}).own["typography.font_family"] == family


@pytest.mark.parametrize(
    "family",
    [
        "",
        " Inter",
        "Inter,",
        "Inter,  serif",
        "Source Sans 3",  # CSS exige comillas si una palabra empieza con un número
        "Inter; color: red",
        "url(x)",
        "Inter}",
        "'Inter",
        "''",
        "Inter\n",
        "a" * (MAX_FONT_LENGTH + 1),
    ],
)
def test_invalid_fonts(family):
    with invalid(
        "typography.heading_family: debe ser una lista de fuentes de hasta 200 caracteres: "
        f"{shown(family)}"
    ):
        brand(typography={"heading_family": family})


@pytest.mark.parametrize(
    ("name", "options"),
    [("radius", ["none", "small", "medium", "large"]), ("scheme", ["light", "dark", "system"])],
)
def test_options(name, options):
    for option in options:
        assert brand(**{name: option}).own == {name: option}
    with invalid(f"{name}: debe ser {', '.join(options)}: 'otro'"):
        brand(**{name: "otro"})


def test_icon_sets():
    for option in ["outlined", "rounded", "sharp"]:
        assert brand(icons={"set": option}).own == {"icons.set": option}
    with invalid("icons.set: debe ser outlined, rounded, sharp: 'Rounded'"):
        brand(icons={"set": "Rounded"})


@pytest.mark.parametrize("raw", [None, 7, True, ["#FFFFFF"], {"a": 1}])
def test_every_value_must_be_text(raw):
    names = ["display_name", "colors.text", "icons.logo", "icons.set", "typography.font_family"]
    with invalid("; ".join(f"{name}: debe ser texto: {raw!r}" for name in names)):
        brand(
            display_name=raw,
            colors={"text": raw},
            icons={"logo": raw, "set": raw},
            typography={"font_family": raw},
        )


# --- Contraste ----------------------------------------------------------------------------


def test_luminance_of_each_channel():
    assert luminance("#000000") == 0
    assert luminance("#FFFFFF") == pytest.approx(1)
    assert luminance("#FF0000") == pytest.approx(0.2126)
    assert luminance("#00FF00") == pytest.approx(0.7152)
    assert luminance("#0000FF") == pytest.approx(0.0722)


def test_the_two_stretches_of_the_srgb_curve():
    assert luminance("#0A0A0A") == pytest.approx(10 / 255 / 12.92, rel=1e-9)
    assert luminance("#0B0B0B") == pytest.approx(((11 / 255 + 0.055) / 1.055) ** 2.4, rel=1e-9)


def test_contrast_goes_from_1_to_21_in_any_order():
    assert contrast("#FFFFFF", "#000000") == pytest.approx(21)
    assert contrast("#000000", "#FFFFFF") == pytest.approx(21)
    assert contrast("#7A1F3D", "#7A1F3D") == 1
    assert contrast("#777777", "#FFFFFF") == pytest.approx(4.478, abs=0.001)


def test_the_documented_pairs_are_checked():
    statuses = ["success", "warning", "danger", "info"]
    text = [
        *[(name, back) for name in ["text", "text_muted"] for back in ["background", "surface"]],
        ("on_primary", "primary"),
        *[("on_status", status) for status in statuses],
        *[(status, "surface") for status in statuses],
    ]
    graphic = [("accent", "surface"), ("focus_on_primary", "primary")]
    assert list(CONTRASTS) == [
        (f"colors.{front}", f"colors.{back}", minimum)
        for pairs, minimum in [(text, 4.5), (graphic, 3.0)]
        for front, back in pairs
    ]


def test_the_default_brand_meets_every_contrast():
    for foreground, background, minimum in CONTRASTS:
        assert contrast(DEFAULT_TOKENS[foreground], DEFAULT_TOKENS[background]) >= minimum


def test_a_token_is_measured_against_the_default_of_the_others():
    with invalid(
        "colors.text: contraste 1.07:1 sobre colors.background (#FFFFFF sobre #F5F7FA), "
        "mínimo 4.5:1; colors.text: contraste 1.00:1 sobre colors.surface (#FFFFFF sobre #FFFFFF), "
        "mínimo 4.5:1"
    ):
        brand(colors={"text": "#FFFFFF"})


def test_the_reached_contrast_is_never_rounded_up():
    """#777777 sobre blanco da 4.478: no se muestra como 4.48."""
    with invalid(
        "colors.on_primary: contraste 4.47:1 sobre colors.primary (#FFFFFF sobre #777777), "
        "mínimo 4.5:1"
    ):
        brand(colors={"primary": "#777777", "focus_on_primary": "#000000"})


def test_the_exact_minimum_is_enough(monkeypatch):
    monkeypatch.setattr("audit_catalog.domain.brand.contrast", lambda one, other: 4.5)
    assert brand(colors={"primary": "#777777"}).own == {"colors.primary": "#777777"}


def test_graphics_need_less_contrast_than_text():
    assert brand(colors={"accent": "#949494"}).own == {"colors.accent": "#949494"}  # 3.03
    with invalid(
        "colors.accent: contraste 2.95:1 sobre colors.surface (#969696 sobre #FFFFFF), mínimo 3.0:1"
    ):
        brand(colors={"accent": "#969696"})


def test_the_contrast_is_checked_only_when_every_value_is_valid():
    with invalid("radius: debe ser none, small, medium, large: 'x'"):
        brand(colors={"text": "#FFFFFF"}, radius="x")
