"""Esquemas Pydantic de la API: solo forma y tipos.

Las reglas del negocio (formato del SKU, importes, cantidades) las valida el dominio y sus
errores responden 422 con ``ErrorResponse``; aquí no se duplican.
"""

from pydantic import BaseModel, ConfigDict, Field


class ProductIn(BaseModel):
    sku: str = Field(examples=["TSH-001"])
    name: str = Field(examples=["Polera OrderFlow"])
    price: str = Field(description="Importe decimal como texto", examples=["9990"])
    currency: str = Field(description="Código ISO 4217", examples=["CLP"])
    initial_stock: int = Field(default=0, description="Unidades iniciales en bodega")


class StockAdjustmentIn(BaseModel):
    change: int = Field(
        description="Unidades a sumar (positivo) o restar (negativo); no puede ser cero",
        examples=[10, -2],
    )


class PriceIn(BaseModel):
    price: str = Field(
        description="Nuevo importe como texto, en la moneda actual del producto", examples=["8990"]
    )


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sku: str
    name: str
    price: str
    currency: str
    on_hand: int = Field(description="Unidades en bodega")
    reserved: int = Field(description="Unidades reservadas por órdenes pendientes")
    available: int = Field(description="on_hand - reserved: lo que se puede vender")
