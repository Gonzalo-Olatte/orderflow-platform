"""Catálogo: la imagen de cada producto y sus atributos dinámicos, sin un esquema fijo.

Cada tenant tiene su propio catálogo, y en él un producto se identifica por su SKU. Los atributos
son pares nombre-valor que el negocio define sobre la marcha (color, talla, garantía): no hay una
lista de nombres permitidos, solo reglas para que todo nombre y todo valor se puedan guardar y
devolver sin sorpresas.

- **Nombre:** minúsculas, dígitos y ``_``, empieza con una letra, hasta ``MAX_NAME_LENGTH``. Así
  nunca trae ``.``, ``$`` ni caracteres nulos, que MongoDB interpretaría como rutas u operadores.
- **Nombres reservados:** el SKU, el nombre, el precio, la moneda y el stock los administra
  orders-inventory. El catálogo no los duplica, en inglés ni en español, en singular ni en plural
  y sin distinguir mayúsculas: una segunda copia del precio o de la moneda podría contradecir a la
  verdadera (un producto nunca cambia de moneda). Los atributos se nombran en singular, así que un
  plural de un nombre reservado es el mismo dato. Se bloquean ``RESERVED_NAMES`` y todo nombre que
  empiece con uno de ``RESERVED_PREFIXES`` (``stock_actual``, ``precios_oferta``).
- **Valor:** texto, entero, decimal, booleano o lista de textos. Un booleano nunca se toma como
  entero, los enteros quedan dentro de lo que JavaScript representa sin perder precisión y los
  decimales deben ser finitos. Los textos se guardan sin espacios a los extremos y deben ser
  Unicode válido (sin mitades sueltas de un par sustituto, que no se pueden guardar). Cada valor
  queda con su tipo exacto (un ``Int64`` del driver vuelve como ``int``).
- **Límites:** hasta ``MAX_ATTRIBUTES`` atributos por producto, textos de hasta
  ``MAX_TEXT_LENGTH`` caracteres y listas de 1 a ``MAX_LIST_ITEMS`` textos.

La **imagen** es opcional y siempre lleva su texto alternativo (``ProductImage``). No es un
atributo: reemplazar los atributos no la toca.

Los mensajes de error muestran el valor recibido recortado (``shown``): un nombre de
cien mil caracteres no vuelve entero en la respuesta.
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from audit_catalog.domain.errors import (
    CatalogAttributeNotFoundError,
    InvalidCatalogProductError,
)
from audit_catalog.domain.rules import image_url, text, visible_text
from audit_catalog.domain.shown import shown
from audit_catalog.domain.tenant import TenantId

MAX_ATTRIBUTES = 50
MAX_NAME_LENGTH = 40
MAX_TEXT_LENGTH = 500
MAX_LIST_ITEMS = 20
MAX_ALT_LENGTH = 200
# El mayor entero que JavaScript (el frontend) representa sin perder precisión.
MAX_SAFE_INTEGER = 2**53 - 1
RESERVED_NAMES = frozenset(
    {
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
    }
)
RESERVED_PREFIXES = (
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

# El mismo formato de SKU que orders-inventory, que es quien los crea.
_SKU_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,31}$")
# Mitades de un par sustituto de UTF-16: solas no son caracteres y no se pueden codificar.
_SURROGATES_START, _SURROGATES_END = 0xD800, 0xDFFF
_NAME_PATTERN = re.compile(rf"^[a-z][a-z0-9_]{{0,{MAX_NAME_LENGTH - 1}}}$")

# La ruta termina en .webp: un ``foto.svg?x=.webp`` también termina así, pero no es una imagen WebP.
_WEBP_PATTERN = re.compile(r"(?:https://[^/?#]+)?/[^?#]*[^/?#]\.webp")

type AttributeValue = str | bool | int | float | tuple[str, ...]


@dataclass(frozen=True, slots=True, order=True)
class Sku:
    """Identificador de producto: 3 a 32 caracteres en mayúsculas, dígitos o guiones."""

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str):
            raise InvalidCatalogProductError(f"El SKU debe ser texto: {shown(self.value)}")
        normalized = self.value.strip().upper()
        if not _SKU_PATTERN.fullmatch(normalized):
            raise InvalidCatalogProductError(f"SKU inválido: {shown(self.value)}")
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class ProductImage:
    """La foto de un producto: su dirección, siempre WebP, y el texto que la describe.

    El texto es obligatorio porque quien usa un lector de pantalla no tiene otra forma de saber qué
    muestra la foto. La dirección sigue las mismas reglas que las imágenes de marca.
    """

    url: str
    alt: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "url", _image_field("url", _webp_url, self.url))
        object.__setattr__(self, "alt", _image_field("alt", _alternative_text, self.alt))


def _webp_url(raw: object) -> str:
    url = image_url(raw)
    if not _WEBP_PATTERN.fullmatch(url):
        raise ValueError(f"debe ser una imagen WebP y terminar en .webp: {shown(raw)}")
    return url


def _alternative_text(raw: object) -> str:
    """Un espacio duro, habitual al copiar de un documento o de una web, vale como uno normal."""
    return visible_text(MAX_ALT_LENGTH, text(raw).replace("\u00a0", " "))


def _image_field(name: str, rule: Callable[[object], str], raw: object) -> str:
    try:
        return rule(raw)
    except ValueError as error:
        raise InvalidCatalogProductError(f"image.{name}: {error}") from error


def attribute_name(raw: object) -> str:
    """El nombre tal cual, si cumple las reglas del módulo."""
    if isinstance(raw, str) and _is_reserved(raw):
        raise InvalidCatalogProductError(
            f"El atributo {shown(raw)} está reservado: lo administra orders-inventory, no el "
            "catálogo"
        )
    if not isinstance(raw, str) or not _NAME_PATTERN.fullmatch(raw):
        raise InvalidCatalogProductError(
            f"Nombre de atributo inválido: {shown(raw)} (minúsculas, dígitos y _, empieza con "
            f"una letra, hasta {MAX_NAME_LENGTH} caracteres)"
        )
    return raw


def _is_reserved(name: str) -> bool:
    lowered = name.lower()
    return lowered in RESERVED_NAMES or lowered.startswith(RESERVED_PREFIXES)


def _text(raw: str, name: str) -> str:
    text = raw.strip()
    if not text:
        raise InvalidCatalogProductError(f"El atributo {name!r} no puede ser un texto vacío")
    if len(text) > MAX_TEXT_LENGTH:
        raise InvalidCatalogProductError(
            f"El atributo {name!r} supera los {MAX_TEXT_LENGTH} caracteres"
        )
    if any(_SURROGATES_START <= ord(char) <= _SURROGATES_END for char in text):
        raise InvalidCatalogProductError(f"El atributo {name!r} no es Unicode válido")
    return text


def attribute_value(name: str, raw: object) -> AttributeValue:
    """El valor normalizado, si es de un tipo admitido y está dentro de los límites."""
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        if abs(raw) > MAX_SAFE_INTEGER:
            raise InvalidCatalogProductError(
                f"El atributo {name!r} debe estar entre {-MAX_SAFE_INTEGER} y {MAX_SAFE_INTEGER}"
            )
        return int(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise InvalidCatalogProductError(f"El atributo {name!r} debe ser un número finito")
        return float(raw)
    if isinstance(raw, str):
        return _text(raw, name)
    if isinstance(raw, list | tuple):
        if not 1 <= len(raw) <= MAX_LIST_ITEMS:
            raise InvalidCatalogProductError(
                f"El atributo {name!r} debe tener entre 1 y {MAX_LIST_ITEMS} elementos"
            )
        if not all(isinstance(item, str) for item in raw):
            raise InvalidCatalogProductError(f"El atributo {name!r} solo admite listas de textos")
        return tuple(_text(item, name) for item in raw)
    raise InvalidCatalogProductError(
        f"El atributo {name!r} debe ser texto, número, booleano o lista de textos; "
        f"se recibió {type(raw).__name__}"
    )


def _validated(attributes: Mapping[str, object]) -> dict[str, AttributeValue]:
    if not isinstance(attributes, Mapping):
        raise InvalidCatalogProductError("Los atributos deben ser un objeto nombre-valor")
    return {attribute_name(name): attribute_value(name, raw) for name, raw in attributes.items()}


def _within_limit(attributes: Mapping[str, AttributeValue]) -> None:
    count = len(attributes)
    if count > MAX_ATTRIBUTES:
        raise InvalidCatalogProductError(
            f"Un producto admite hasta {MAX_ATTRIBUTES} atributos; quedaría con {count}"
        )


class CatalogProduct:
    """Un producto en el catálogo de un tenant, con su imagen y sus atributos dinámicos.

    ``revision`` identifica lo que se leyó del repositorio, que la renueva en cada escritura (y
    al volver a crear un producto borrado) y la usa para que dos cambios simultáneos no se pisen.
    Es ``None`` en un producto que todavía no se guarda.
    """

    def __init__(
        self,
        tenant: TenantId,
        sku: Sku,
        attributes: Mapping[str, object] | None = None,
        revision: str | None = None,
        image: ProductImage | None = None,
    ) -> None:
        validated = _validated(attributes or {})
        _within_limit(validated)
        self._tenant = tenant
        self._sku = sku
        self._attributes = validated
        self._revision = revision
        self._image = image

    @property
    def tenant(self) -> TenantId:
        return self._tenant

    @property
    def sku(self) -> Sku:
        return self._sku

    @property
    def attributes(self) -> Mapping[str, AttributeValue]:
        """Vista de solo lectura, ordenada por nombre."""
        return MappingProxyType(dict(sorted(self._attributes.items())))

    @property
    def revision(self) -> str | None:
        return self._revision

    @property
    def image(self) -> ProductImage | None:
        return self._image

    def change_image(self, image: ProductImage | None) -> None:
        """Pone o reemplaza la imagen; con ``None`` la quita."""
        self._image = image

    def replace_attributes(self, attributes: Mapping[str, object]) -> None:
        """Deja exactamente estos atributos; si alguno es inválido, nada cambia."""
        validated = _validated(attributes)
        _within_limit(validated)
        self._attributes = validated

    def update_attributes(self, changes: Mapping[str, object | None]) -> None:
        """Agrega o cambia los atributos dados y quita los que vienen con ``None``.

        Quitar uno que no existe no hace nada. Si algún cambio es inválido, nada cambia.
        """
        if not isinstance(changes, Mapping):
            raise InvalidCatalogProductError("Los atributos deben ser un objeto nombre-valor")
        removed = {attribute_name(name) for name, raw in changes.items() if raw is None}
        updated = _validated({name: raw for name, raw in changes.items() if raw is not None})
        result = {
            name: value for name, value in self._attributes.items() if name not in removed
        } | updated
        _within_limit(result)
        self._attributes = result

    def remove_attribute(self, name: str) -> None:
        """Quita un atributo; si no lo tiene, ``CatalogAttributeNotFoundError``."""
        attribute_name(name)
        if name not in self._attributes:
            raise CatalogAttributeNotFoundError(
                f"El producto {self._sku} no tiene el atributo {name!r}"
            )
        del self._attributes[name]
