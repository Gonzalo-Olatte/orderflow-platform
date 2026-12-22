"""``/tenants/{tenant_id}/brand``: la marca con que el panel se muestra a cada tenant.

El tenant va en la ruta, igual que en ``/tenants/{id}`` de orders-inventory. Sin autenticación hasta
la 4.11, como el resto de la API: entonces solo el administrador del tenant podrá cambiarla.
"""

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, FastAPI
from pydantic import BaseModel, Field

from audit_catalog.application.ports import BrandRepository
from audit_catalog.application.use_cases.brand import get_brand, save_brand
from audit_catalog.domain.brand import Brand, grouped
from audit_catalog.infrastructure.api.errors import BRAND_TAG, error_responses

_EXAMPLE = {
    "display_name": "Tienda Andes",
    "colors": {"primary": "#7A1F3D", "on_primary": "#FFFFFF"},
    "icons": {"logo": "https://cdn.example.com/tienda-andes/logo.svg", "set": "rounded"},
    "images": {"empty_catalog": "https://cdn.example.com/tienda-andes/empty-catalog.svg"},
    "radius": "large",
    "scheme": "light",
}


class BrandColors(BaseModel):
    """Colores ``#RRGGBB``."""

    primary: str = Field(examples=["#7A1F3D"])
    on_primary: str
    accent: str
    background: str
    surface: str
    text: str
    text_muted: str
    border: str
    success: str
    warning: str
    danger: str
    info: str
    on_status: str
    focus_on_primary: str


class BrandIcons(BaseModel):
    logo: str = Field(description="URL https o ruta del panel; mostrarla con <img>")
    favicon: str
    set: Literal["outlined", "rounded", "sharp"]


class BrandImages(BaseModel):
    """URL https o rutas del panel; mostrarlas con <img>."""

    empty_catalog: str
    empty_orders: str
    empty_cart: str
    empty_timeline: str
    error: str


class BrandTypography(BaseModel):
    font_family: str
    heading_family: str


class BrandOut(BaseModel):
    """Todos los tokens; los que el tenant no definió traen el valor por defecto."""

    tenant_id: str = Field(examples=["tienda-andes"])
    display_name: str = Field(examples=["Tienda Andes"])
    colors: BrandColors
    icons: BrandIcons
    images: BrandImages
    typography: BrandTypography
    radius: Literal["none", "small", "medium", "large"]
    scheme: Literal["light", "dark", "system"]


def to_out(brand: Brand) -> BrandOut:
    return BrandOut.model_validate({"tenant_id": str(brand.tenant), **grouped(brand.tokens)})


def brand_router(brands: BrandRepository) -> APIRouter:
    router = APIRouter(prefix="/tenants/{tenant_id}/brand", tags=[BRAND_TAG])

    @router.get("", responses=error_responses(422, 503))
    def read_brand(tenant_id: str) -> BrandOut:
        """La marca completa del tenant; si no guardó una, la marca por defecto de OrderFlow."""
        return to_out(get_brand(brands, tenant_id))

    @router.put("", responses=error_responses(422, 503))
    def replace_brand(
        tenant_id: str, body: Annotated[dict[str, Any], Body(examples=[_EXAMPLE])]
    ) -> BrandOut:
        """Reemplaza la marca completa y devuelve cómo queda.

        Todos los tokens son opcionales: el que no viene vuelve al valor por defecto. Un token
        desconocido, un valor inválido o un contraste menor que WCAG AA responde 422 con un mensaje
        por token, y nada cambia.
        """
        return to_out(save_brand(brands, tenant_id, body))

    return router


def register_brand(app: FastAPI, brands: BrandRepository) -> None:
    app.include_router(brand_router(brands))
