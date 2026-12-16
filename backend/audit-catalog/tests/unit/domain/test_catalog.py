import math
import re
from typing import Any

import pytest

from audit_catalog.domain.catalog import (
    MAX_ATTRIBUTES,
    MAX_LIST_ITEMS,
    MAX_NAME_LENGTH,
    MAX_SAFE_INTEGER,
    MAX_SHOWN,
    MAX_TEXT_LENGTH,
    RESERVED_NAMES,
    RESERVED_PREFIXES,
    CatalogProduct,
    Sku,
    TenantId,
    attribute_name,
    attribute_value,
    shown,
)
from audit_catalog.domain.errors import (
    CatalogAttributeNotFoundError,
    DomainError,
    InvalidCatalogProductError,
)

NAME_RULE = "(minúsculas, dígitos y _, empieza con una letra, hasta 40 caracteres)"
TYPE_RULE = "debe ser texto, número, booleano o lista de textos"


def invalid(message: str) -> Any:
    return pytest.raises(InvalidCatalogProductError, match=f"^{re.escape(message)}$")


def product(**attributes: object) -> CatalogProduct:
    return CatalogProduct(TenantId("default"), Sku("TSH-001"), attributes)


def full_product() -> CatalogProduct:
    return product(**{f"a{index}": index for index in range(MAX_ATTRIBUTES)})


def test_the_catalog_errors_are_domain_errors():
    assert issubclass(InvalidCatalogProductError, DomainError)
    assert issubclass(CatalogAttributeNotFoundError, DomainError)


def test_the_limits_are_the_documented_ones():
    assert (MAX_ATTRIBUTES, MAX_NAME_LENGTH, MAX_TEXT_LENGTH, MAX_LIST_ITEMS) == (50, 40, 500, 20)
    assert MAX_SAFE_INTEGER == 9007199254740991
    assert {
        "sku",
        "skus",
        "name",
        "names",
        "nombre",
        "nombres",
        "price",
        "prices",
        "precio",
        "precios",
        "currency",
        "currencies",
        "moneda",
        "monedas",
        "stock",
        "stocks",
    } == RESERVED_NAMES
    assert RESERVED_PREFIXES == (
        "price_",
        "prices_",
        "precio_",
        "precios_",
        "currency_",
        "currencies_",
        "moneda_",
        "monedas_",
        "stock_",
        "stocks_",
    )
    assert MAX_SHOWN == 60


# --- Tenant -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["default", "a", "9", "tienda-2", "a" * 32, "0-z"])
def test_valid_tenants(value):
    assert TenantId(value).value == value
    assert str(TenantId(value)) == value


@pytest.mark.parametrize(
    "value", ["", "Default", "-a", "a-", "a" * 33, "a/b", "a b", "a_b", " a", "ñandu", 7, None]
)
def test_invalid_tenants(value):
    with invalid(f"Tenant inválido: {value!r}"):
        TenantId(value)


# --- SKU ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "value"),
    [("TSH-001", "TSH-001"), (" tsh-001 ", "TSH-001"), ("AB1", "AB1"), ("A" * 32, "A" * 32)],
)
def test_the_sku_is_normalized_like_in_orders_inventory(raw, value):
    assert Sku(raw).value == value
    assert str(Sku(raw)) == value


@pytest.mark.parametrize("raw", ["", "AB", "A" * 33, "-AB", "A/B", "A B", "A_B", "ÑAN"])
def test_invalid_skus(raw):
    with invalid(f"SKU inválido: {raw!r}"):
        Sku(raw)


def test_a_sku_must_be_text():
    with invalid("El SKU debe ser texto: 101"):
        Sku(101)  # type: ignore[arg-type]


def test_skus_compare_by_value():
    assert Sku("tsh-001") == Sku("TSH-001")
    assert Sku("AAA") < Sku("AAB")


# --- Nombres de atributo ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["color", "t", "garantia_meses", "talla2", "a" * MAX_NAME_LENGTH])
def test_valid_attribute_names(name):
    assert attribute_name(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "",
        "Color",
        "2talla",
        "_color",
        "a" * (MAX_NAME_LENGTH + 1),
        "color.base",
        "$set",
        "co$lor",
        "col\x00or",
        "co lor",
        "garantía",
        "talla-s",
        "color\n",
        5,
        None,
    ],
)
def test_invalid_attribute_names(name):
    with invalid(f"Nombre de atributo inválido: {name!r} {NAME_RULE}"):
        attribute_name(name)


@pytest.mark.parametrize("name", sorted(RESERVED_NAMES))
def test_orders_inventory_owns_the_reserved_names(name):
    with invalid(
        f"El atributo {name!r} está reservado: lo administra orders-inventory, no el catálogo"
    ):
        attribute_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "Precio",
        "PRICE",
        "Moneda",
        "Name",
        "NOMBRE",
        "Stock",
        "SKU",
        "stock_actual",
        "Stock_Minimo",
        "precio_oferta",
        "price_list",
        "currency_code",
        "moneda_local",
        "stock_",
        "Precios",
        "PRICES",
        "monedas",
        "Currencies",
        "names",
        "Nombres",
        "STOCKS",
        "skus",
        "precios_oferta",
        "prices_list",
        "monedas_aceptadas",
        "currencies_code",
        "Stocks_Bodega",
    ],
)
def test_reserved_names_in_any_case_and_with_reserved_prefixes(name):
    with invalid(
        f"El atributo {name!r} está reservado: lo administra orders-inventory, no el catálogo"
    ):
        attribute_name(name)


@pytest.mark.parametrize(
    "name",
    ["pricey", "nombre_corto", "sku_proveedor", "monedero", "a_stock", "preciosa", "stockista"],
)
def test_names_that_only_resemble_a_reserved_one_are_free(name):
    assert attribute_name(name) == name


@pytest.mark.parametrize("name", sorted(RESERVED_NAMES))
def test_each_reserved_name_and_whether_it_also_works_as_a_prefix(name):
    with invalid(
        f"El atributo {name!r} está reservado: lo administra orders-inventory, no el catálogo"
    ):
        attribute_name(name)
    if f"{name}_" in RESERVED_PREFIXES:
        with invalid(
            f"El atributo '{name}_x' está reservado: lo administra orders-inventory, no el catálogo"
        ):
            attribute_name(f"{name}_x")
    else:  # sku y name/nombre se bloquean solo con el nombre exacto
        assert attribute_name(f"{name}_x") == f"{name}_x"


def test_a_price_and_a_currency_in_spanish_are_rejected():
    with invalid(
        "El atributo 'precio' está reservado: lo administra orders-inventory, no el catálogo"
    ):
        product(precio=1, moneda="USD")


def test_a_long_received_value_is_shown_cut():
    assert shown("x" * (MAX_SHOWN - 2)) == "'" + "x" * (MAX_SHOWN - 2) + "'"
    assert shown("x" * (MAX_SHOWN - 1)) == "'" + "x" * (MAX_SHOWN - 2) + "…"
    assert shown(7) == "7"


def test_an_integer_too_long_to_show_is_named_by_its_type():
    with invalid("El SKU debe ser texto: <int demasiado largo>"):
        Sku(10**5000)  # type: ignore[arg-type]


def test_an_enormous_name_does_not_come_back_whole():
    name = "Z" * 100_000

    with pytest.raises(InvalidCatalogProductError) as raised:
        attribute_name(name)

    assert str(raised.value) == f"Nombre de atributo inválido: '{'Z' * 58}… {NAME_RULE}"


@pytest.mark.parametrize(
    ("make", "raw"),
    [
        (lambda raw: TenantId(raw), "t" * 100),
        (lambda raw: Sku(raw), "S" * 100),
        (lambda raw: Sku(raw), 10**100),
    ],
)
def test_tenants_and_skus_also_show_the_value_cut(make, raw):
    with pytest.raises(InvalidCatalogProductError) as raised:
        make(raw)
    assert shown(raw) in str(raised.value)
    assert len(str(raised.value)) < 100


# --- Valores de atributo ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("azul", "azul"),
        ("  azul marino ", "azul marino"),
        ("x" * MAX_TEXT_LENGTH, "x" * MAX_TEXT_LENGTH),
        (True, True),
        (False, False),
        (0, 0),
        (-12, -12),
        (MAX_SAFE_INTEGER, MAX_SAFE_INTEGER),
        (-MAX_SAFE_INTEGER, -MAX_SAFE_INTEGER),
        (1.5, 1.5),
        (-0.25, -0.25),
        (1e300, 1e300),
        (["S", " M "], ("S", "M")),
        (("S",), ("S",)),
        (["x"] * MAX_LIST_ITEMS, ("x",) * MAX_LIST_ITEMS),
    ],
)
def test_admitted_values(raw, value):
    assert attribute_value("talla", raw) == value


@pytest.mark.parametrize(("raw", "kind"), [(True, bool), (1, int), (1.0, float), ("1", str)])
def test_each_value_keeps_its_type(raw, kind):
    assert type(attribute_value("x", raw)) is kind


class Wide(int):
    pass


class Precise(float):
    pass


class Label(str):
    __slots__ = ()


@pytest.mark.parametrize(
    ("raw", "kind"), [(Wide(7), int), (Precise(0.5), float), (Label("x"), str)]
)
def test_subclasses_are_stored_with_the_exact_type(raw, kind):
    value = attribute_value("x", raw)
    assert (type(value), value) == (kind, raw)


@pytest.mark.parametrize("raw", ["\ud800", "a\udfffb", "\udbff\udc00"])
def test_a_text_must_be_valid_unicode(raw):
    with invalid("El atributo 'color' no es Unicode válido"):
        attribute_value("color", raw)


def test_every_item_of_a_list_must_be_valid_unicode():
    with invalid("El atributo 'talla' no es Unicode válido"):
        attribute_value("talla", ["S", "\ud83d"])


@pytest.mark.parametrize("raw", ["\ud7ff", "\ue000", "ñandú 😀"])
def test_characters_next_to_the_surrogates_are_valid(raw):
    assert attribute_value("color", raw) == raw


@pytest.mark.parametrize("raw", ["", "   ", "\n"])
def test_a_text_cannot_be_empty(raw):
    with invalid("El atributo 'color' no puede ser un texto vacío"):
        attribute_value("color", raw)


def test_a_text_has_a_maximum_length():
    with invalid(f"El atributo 'color' supera los {MAX_TEXT_LENGTH} caracteres"):
        attribute_value("color", "x" * (MAX_TEXT_LENGTH + 1))


def test_the_length_is_measured_without_surrounding_spaces():
    assert attribute_value("color", f" {'x' * MAX_TEXT_LENGTH} ") == "x" * MAX_TEXT_LENGTH


@pytest.mark.parametrize("raw", [MAX_SAFE_INTEGER + 1, -MAX_SAFE_INTEGER - 1, 2**64, -(2**70)])
def test_integers_must_fit_in_javascript(raw):
    with invalid(
        f"El atributo 'umbral_min' debe estar entre {-MAX_SAFE_INTEGER} y {MAX_SAFE_INTEGER}"
    ):
        attribute_value("umbral_min", raw)


@pytest.mark.parametrize("raw", [math.nan, math.inf, -math.inf])
def test_decimals_must_be_finite(raw):
    with invalid("El atributo 'peso' debe ser un número finito"):
        attribute_value("peso", raw)


@pytest.mark.parametrize("raw", [[], ["x"] * (MAX_LIST_ITEMS + 1)])
def test_a_list_has_between_1_and_20_items(raw):
    with invalid(f"El atributo 'talla' debe tener entre 1 y {MAX_LIST_ITEMS} elementos"):
        attribute_value("talla", raw)


@pytest.mark.parametrize("raw", [["S", 1], [True], [["S"]], [None]])
def test_a_list_only_holds_texts(raw):
    with invalid("El atributo 'talla' solo admite listas de textos"):
        attribute_value("talla", raw)


def test_every_item_of_a_list_follows_the_text_rules():
    with invalid("El atributo 'talla' no puede ser un texto vacío"):
        attribute_value("talla", ["S", " "])


@pytest.mark.parametrize(
    ("raw", "kind"), [(None, "NoneType"), ({"a": 1}, "dict"), ({"S"}, "set"), (b"x", "bytes")]
)
def test_other_types_are_rejected(raw, kind):
    with invalid(f"El atributo 'color' {TYPE_RULE}; se recibió {kind}"):
        attribute_value("color", raw)


# --- Producto -----------------------------------------------------------------------------


def test_a_new_product_keeps_its_tenant_sku_and_attributes():
    created = CatalogProduct(
        TenantId("tienda"), Sku("tsh-001"), {"talla": ["S"], "color": " azul "}
    )

    assert created.tenant == TenantId("tienda")
    assert created.sku == Sku("TSH-001")
    assert dict(created.attributes) == {"color": "azul", "talla": ("S",)}
    assert created.revision is None


def test_a_product_may_start_without_attributes():
    assert dict(CatalogProduct(TenantId("t"), Sku("ABC")).attributes) == {}


def test_the_attributes_are_listed_by_name_and_read_only():
    attributes = product(zeta=1, alfa=2, medio=3).attributes

    assert list(attributes) == ["alfa", "medio", "zeta"]
    with pytest.raises(TypeError):
        attributes["alfa"] = 5  # type: ignore[index]


def test_a_stored_product_keeps_its_revision():
    assert CatalogProduct(TenantId("t"), Sku("ABC"), {}, revision="r7").revision == "r7"


def test_a_product_validates_its_attributes():
    with invalid(f"Nombre de atributo inválido: 'Color' {NAME_RULE}"):
        product(Color="azul")


def test_the_attributes_must_be_a_mapping():
    with invalid("Los atributos deben ser un objeto nombre-valor"):
        CatalogProduct(TenantId("t"), Sku("ABC"), [("color", "azul")])  # type: ignore[arg-type]


def test_a_product_admits_up_to_50_attributes():
    assert len(full_product().attributes) == MAX_ATTRIBUTES
    with invalid(f"Un producto admite hasta {MAX_ATTRIBUTES} atributos; quedaría con 51"):
        product(**{f"a{index}": index for index in range(MAX_ATTRIBUTES + 1)})


def test_replacing_leaves_exactly_the_given_attributes():
    changed = product(color="azul", talla="M")

    changed.replace_attributes({"garantia_meses": 12})

    assert dict(changed.attributes) == {"garantia_meses": 12}


def test_replacing_with_an_invalid_attribute_changes_nothing():
    changed = product(color="azul")

    with invalid("El atributo 'peso' debe ser un número finito"):
        changed.replace_attributes({"talla": "M", "peso": math.nan})

    assert dict(changed.attributes) == {"color": "azul"}


def test_replacing_respects_the_limit():
    changed = product()
    with invalid(f"Un producto admite hasta {MAX_ATTRIBUTES} atributos; quedaría con 51"):
        changed.replace_attributes({f"a{index}": index for index in range(MAX_ATTRIBUTES + 1)})


def test_replacing_needs_a_mapping():
    with invalid("Los atributos deben ser un objeto nombre-valor"):
        product().replace_attributes(["color"])  # type: ignore[arg-type]


def test_updating_adds_changes_and_removes():
    changed = product(color="azul", talla="M", garantia_meses=6)

    changed.update_attributes({"color": "rojo", "garantia_meses": None, "material": "algodón"})

    assert dict(changed.attributes) == {"color": "rojo", "material": "algodón", "talla": "M"}


def test_removing_an_absent_attribute_through_an_update_does_nothing():
    changed = product(color="azul")

    changed.update_attributes({"talla": None})

    assert dict(changed.attributes) == {"color": "azul"}


def test_an_update_with_an_invalid_change_changes_nothing():
    changed = product(color="azul", talla="M")

    with invalid("El atributo 'peso' debe ser un número finito"):
        changed.update_attributes({"talla": None, "color": "rojo", "peso": math.inf})

    assert dict(changed.attributes) == {"color": "azul", "talla": "M"}


def test_an_update_cannot_remove_with_an_invalid_name():
    with invalid(f"Nombre de atributo inválido: 'Talla' {NAME_RULE}"):
        product(talla="M").update_attributes({"Talla": None})


def test_an_update_counts_what_remains():
    full = full_product()

    full.update_attributes({"a0": None, "nuevo": 1})

    assert len(full.attributes) == MAX_ATTRIBUTES
    assert "nuevo" in full.attributes
    with invalid(f"Un producto admite hasta {MAX_ATTRIBUTES} atributos; quedaría con 51"):
        full.update_attributes({"otro": 1})


def test_an_update_of_existing_attributes_does_not_count_them_twice():
    full = full_product()

    full.update_attributes({"a1": "cambiado"})

    assert full.attributes["a1"] == "cambiado"


def test_updating_needs_a_mapping():
    with invalid("Los atributos deben ser un objeto nombre-valor"):
        product().update_attributes([("color", None)])  # type: ignore[arg-type]


def test_removing_an_attribute():
    changed = product(color="azul", talla="M")

    changed.remove_attribute("talla")

    assert dict(changed.attributes) == {"color": "azul"}


def test_removing_an_attribute_the_product_does_not_have():
    with pytest.raises(
        CatalogAttributeNotFoundError,
        match=f"^{re.escape("El producto TSH-001 no tiene el atributo 'talla'")}$",
    ):
        product(color="azul").remove_attribute("talla")


def test_removing_with_an_invalid_name():
    with invalid(f"Nombre de atributo inválido: 'Talla' {NAME_RULE}"):
        product(color="azul").remove_attribute("Talla")
