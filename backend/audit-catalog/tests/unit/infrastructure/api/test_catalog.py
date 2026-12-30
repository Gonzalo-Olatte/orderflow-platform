"""``/catalog/products`` con el repositorio en memoria."""

import pytest
from fastapi.testclient import TestClient

from audit_catalog.application.ports import StoreUnavailableError
from audit_catalog.application.use_cases.catalog import MAX_ATTEMPTS
from audit_catalog.infrastructure.api.app import create_app
from audit_catalog.infrastructure.api.catalog import DEFAULT_TENANT, current_tenant
from audit_catalog.infrastructure.observability.json_logging import configure_logging
from tests.unit.fakes import InMemoryBrands, InMemoryCatalog, InMemoryEventStore, idle_feed

PRODUCTS = "/catalog/products"
IMAGE = {"url": "/assets/products/jacket.webp", "alt": "Chaqueta azul y naranja"}


async def answers() -> None:
    return None


def api(catalog: InMemoryCatalog) -> TestClient:
    return TestClient(
        create_app(
            {"mongodb": answers}, InMemoryEventStore(), catalog, idle_feed, brands=InMemoryBrands()
        )
    )


@pytest.fixture
def catalog() -> InMemoryCatalog:
    return InMemoryCatalog()


@pytest.fixture
def client(catalog) -> TestClient:
    client = api(catalog)
    created = client.post(PRODUCTS, json={"sku": "TSH-001", "attributes": {"color": "azul"}})
    assert created.status_code == 201
    return client


def test_creating_a_product_returns_it_normalized(catalog):
    response = api(catalog).post(
        PRODUCTS,
        json={
            "sku": "mug-002",
            "attributes": {"talla": [" S", "M"], "apto_microondas": True, "capacidad_ml": 350},
        },
    )

    assert response.status_code == 201
    assert response.json() == {
        "sku": "MUG-002",
        "attributes": {"apto_microondas": True, "capacidad_ml": 350, "talla": ["S", "M"]},
        "image": None,
    }


def test_a_product_may_be_created_without_attributes(catalog):
    response = api(catalog).post(PRODUCTS, json={"sku": "CAP-004"})
    assert (response.status_code, response.json()) == (
        201,
        {"sku": "CAP-004", "attributes": {}, "image": None},
    )


def test_values_keep_their_json_type(client):
    attributes = {"booleano": True, "entero": 1, "decimal": 1.5, "texto": "1", "lista": ["1"]}
    client.put(f"{PRODUCTS}/TSH-001/attributes", json={"attributes": attributes})

    body = client.get(f"{PRODUCTS}/TSH-001").content

    assert body == (
        b'{"sku":"TSH-001","attributes":{"booleano":true,"decimal":1.5,"entero":1,'
        b'"lista":["1"],"texto":"1"},"image":null}'
    )


def test_creating_an_existing_sku_conflicts(client):
    response = client.post(PRODUCTS, json={"sku": "tsh-001", "attributes": {}})

    assert response.status_code == 409
    assert response.json() == {
        "error": "CatalogProductAlreadyExistsError",
        "detail": "El producto TSH-001 ya está en el catálogo",
    }


@pytest.mark.parametrize(
    ("attributes", "detail"),
    [
        (
            {"price": 9990},
            "El atributo 'price' está reservado: lo administra orders-inventory, no el catálogo",
        ),
        (
            {"color": None},
            "El atributo 'color' debe ser texto, número, booleano o lista de "
            "textos; se recibió NoneType",
        ),
        (
            {"medida": {"alto": 1}},
            "El atributo 'medida' debe ser texto, número, booleano o "
            "lista de textos; se recibió dict",
        ),
        (
            {"color.base": "azul"},
            "Nombre de atributo inválido: 'color.base' (minúsculas, dígitos "
            "y _, empieza con una letra, hasta 40 caracteres)",
        ),
    ],
)
def test_attributes_that_break_the_rules_are_rejected(catalog, attributes, detail):
    response = api(catalog).post(PRODUCTS, json={"sku": "TSH-001", "attributes": attributes})

    assert response.status_code == 422
    assert response.json() == {"error": "InvalidCatalogProductError", "detail": detail}
    assert catalog.products == {}


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        (
            {"sku": "TSH-001", "attributes": ["color"]},
            "body.attributes: Input should be a valid dictionary",
        ),
        ({"attributes": {}}, "body.sku: Field required"),
    ],
)
def test_a_body_that_breaks_the_schema_is_rejected(catalog, body, detail):
    response = api(catalog).post(PRODUCTS, json=body)
    assert (response.status_code, response.json()) == (
        422,
        {"error": "InvalidRequestError", "detail": detail},
    )


def test_unreadable_json_is_rejected(catalog):
    response = api(catalog).post(
        PRODUCTS, content=b'{"sku": ', headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["error"] == "InvalidRequestError"


def test_an_unknown_route_or_method_answers_with_the_same_body(client):
    missing = client.get("/catalog/nada")
    not_allowed = client.put(PRODUCTS)

    assert (missing.status_code, missing.json()) == (
        404,
        {"error": "NotFound", "detail": "Not Found"},
    )
    assert (not_allowed.status_code, not_allowed.json()["error"]) == (405, "MethodNotAllowed")


def test_getting_a_product(client):
    response = client.get(f"{PRODUCTS}/tsh-001")
    assert (response.status_code, response.json()) == (
        200,
        {"sku": "TSH-001", "attributes": {"color": "azul"}, "image": None},
    )


def test_getting_an_absent_product(client):
    response = client.get(f"{PRODUCTS}/MUG-002")
    assert (response.status_code, response.json()) == (
        404,
        {
            "error": "CatalogProductNotFoundError",
            "detail": "El producto MUG-002 no está en el catálogo",
        },
    )


def test_an_invalid_sku_in_the_path(client):
    response = client.get(f"{PRODUCTS}/x")
    assert (response.status_code, response.json()) == (
        422,
        {"error": "InvalidCatalogProductError", "detail": "SKU inválido: 'x'"},
    )


def test_listing_by_pages(client):
    for sku in ["BAG-005", "CAP-004"]:
        client.post(PRODUCTS, json={"sku": sku})

    first = client.get(PRODUCTS, params={"limit": 2}).json()
    last = client.get(PRODUCTS, params={"limit": 2, "after": first["next_after"]}).json()

    assert first == {
        "products": [
            {"sku": "BAG-005", "attributes": {}, "image": None},
            {"sku": "CAP-004", "attributes": {}, "image": None},
        ],
        "next_after": "CAP-004",
    }
    assert last == {
        "products": [{"sku": "TSH-001", "attributes": {"color": "azul"}, "image": None}],
        "next_after": None,
    }


def test_the_default_page_has_50_products(catalog):
    client = api(catalog)
    for index in range(51):
        client.post(PRODUCTS, json={"sku": f"SKU-{index:03}"})

    page = client.get(PRODUCTS).json()

    assert len(page["products"]) == 50
    assert page["next_after"] == "SKU-049"


@pytest.mark.parametrize("limit", [0, 101, "x"])
def test_the_page_size_goes_from_1_to_100(client, limit):
    response = client.get(PRODUCTS, params={"limit": limit})
    assert (response.status_code, response.json()["error"]) == (422, "InvalidRequestError")


def test_replacing_the_attributes(client):
    response = client.put(
        f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"garantia_meses": 12}}
    )
    assert (response.status_code, response.json()) == (
        200,
        {"sku": "TSH-001", "attributes": {"garantia_meses": 12}, "image": None},
    )


def test_updating_and_removing_with_null(client):
    response = client.patch(
        f"{PRODUCTS}/TSH-001/attributes",
        json={"attributes": {"color": None, "talla": "M", "peso_kg": 0.2}},
    )
    assert (response.status_code, response.json()) == (
        200,
        {"sku": "TSH-001", "attributes": {"peso_kg": 0.2, "talla": "M"}, "image": None},
    )


def test_changing_an_absent_product(client):
    response = client.patch(f"{PRODUCTS}/MUG-002/attributes", json={"attributes": {"a": 1}})
    assert (response.status_code, response.json()["error"]) == (404, "CatalogProductNotFoundError")


def test_removing_an_attribute(client):
    removed = client.delete(f"{PRODUCTS}/TSH-001/attributes/color")
    again = client.delete(f"{PRODUCTS}/TSH-001/attributes/color")

    assert (removed.status_code, removed.content) == (204, b"")
    assert client.get(f"{PRODUCTS}/TSH-001").json()["attributes"] == {}
    assert (again.status_code, again.json()) == (
        404,
        {
            "error": "CatalogAttributeNotFoundError",
            "detail": "El producto TSH-001 no tiene el atributo 'color'",
        },
    )


def test_deleting_a_product(client):
    deleted = client.delete(f"{PRODUCTS}/TSH-001")
    again = client.delete(f"{PRODUCTS}/TSH-001")

    assert (deleted.status_code, deleted.content) == (204, b"")
    assert (again.status_code, again.json()["error"]) == (404, "CatalogProductNotFoundError")


def test_too_many_concurrent_changes_answer_409(catalog, client):
    catalog.concurrent_writes = MAX_ATTEMPTS

    response = client.patch(f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"a": 1}})

    assert (response.status_code, response.json()["error"]) == (409, "CatalogUpdateConflictError")


def test_an_unavailable_store_answers_503_without_its_details(json_logs):
    client = api(InMemoryCatalog(StoreUnavailableError("mongo-interno:27017 no responde")))
    configure_logging("DEBUG", json_logs.stream)  # create_app escribe a stdout; aquí se captura

    response = client.get(f"{PRODUCTS}/TSH-001")

    assert response.status_code == 503
    assert response.json() == {
        "error": "StoreUnavailableError",
        "detail": "El catálogo no está disponible; reintentar",
    }
    [line] = [line for line in json_logs() if line["logger"] == "audit_catalog.catalog"]
    assert (line["level"], line["message"], line["error"]) == (
        "WARNING",
        "catalog.store.unavailable",
        "mongo-interno:27017 no responde",
    )


def test_every_request_uses_the_tenant_of_the_single_dependency(catalog, client):
    assert current_tenant() == DEFAULT_TENANT == "default"
    client.app.dependency_overrides[current_tenant] = lambda: "otra-tienda"

    assert client.get(f"{PRODUCTS}/TSH-001").status_code == 404
    assert client.post(PRODUCTS, json={"sku": "TSH-001"}).status_code == 201
    assert set(catalog.products) == {("default", "TSH-001"), ("otra-tienda", "TSH-001")}


def test_openapi_documents_the_catalog(client):
    paths = client.get("/openapi.json").json()["paths"]
    responses = {
        (path, method): set(operation["responses"])
        for path, operations in paths.items()
        if path.startswith(PRODUCTS)
        for method, operation in operations.items()
    }
    update = {"400", "404", "409", "413", "422", "503"}
    assert responses == {
        (PRODUCTS, "get"): {"200", "422", "503"},
        (PRODUCTS, "post"): {"201", "400", "409", "413", "422", "503"},
        (f"{PRODUCTS}/{{sku}}", "get"): {"200", "404", "422", "503"},
        (f"{PRODUCTS}/{{sku}}", "delete"): {"204", "404", "422", "503"},
        (f"{PRODUCTS}/{{sku}}/attributes", "put"): {*update, "200"},
        (f"{PRODUCTS}/{{sku}}/attributes", "patch"): {*update, "200"},
        (f"{PRODUCTS}/{{sku}}/attributes/{{name}}", "delete"): {"204", "404", "409", "422", "503"},
        (f"{PRODUCTS}/{{sku}}/image", "put"): {*update, "200"},
        (f"{PRODUCTS}/{{sku}}/image", "delete"): {"204", "404", "409", "422", "503"},
    }


def test_a_text_with_invalid_unicode_answers_422(catalog):
    """``\\ud800`` es JSON válido, pero no se puede guardar ni volver a escribir como JSON."""
    response = api(catalog).post(
        PRODUCTS,
        content=b'{"sku": "TSH-001", "attributes": {"color": "\\ud800"}}',
        headers={"Content-Type": "application/json"},
    )

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidCatalogProductError",
            "detail": "El atributo 'color' no es Unicode válido",
        },
    )
    assert catalog.products == {}


def test_a_price_and_a_currency_in_spanish_answer_422(client):
    response = client.patch(
        f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"precio": 1, "moneda": "USD"}}
    )

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidCatalogProductError",
            "detail": "El atributo 'precio' está reservado: lo administra orders-inventory, no el "
            "catálogo",
        },
    )
    assert client.get(f"{PRODUCTS}/TSH-001").json()["attributes"] == {"color": "azul"}


def test_an_enormous_name_does_not_come_back_in_the_response(client):
    response = client.patch(
        f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"Z" * 100_000: 1}}
    )

    assert response.status_code == 422
    assert len(response.content) < 300


def test_a_route_without_a_known_tag_also_answers_503(json_logs):
    app = create_app(
        {"mongodb": answers},
        InMemoryEventStore(),
        InMemoryCatalog(),
        idle_feed,
        brands=InMemoryBrands(),
    )
    configure_logging("DEBUG", json_logs.stream)

    @app.get("/sin-tag")
    def untagged() -> None:
        raise StoreUnavailableError("mongo-interno no responde")

    response = TestClient(app).get("/sin-tag")

    assert (response.status_code, response.json()) == (
        503,
        {"error": "StoreUnavailableError", "detail": "El servicio no está disponible; reintentar"},
    )
    [line] = [line for line in json_logs() if line["logger"] == "audit_catalog.api"]
    assert (line["level"], line["message"]) == ("WARNING", "api.store.unavailable")


def test_a_plural_of_a_reserved_name_answers_422(client):
    response = client.patch(f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"precios": [1]}})

    assert (response.status_code, response.json()) == (
        422,
        {
            "error": "InvalidCatalogProductError",
            "detail": "El atributo 'precios' está reservado: lo administra orders-inventory, no el "
            "catálogo",
        },
    )


def test_a_product_may_be_created_with_its_image(catalog):
    client = api(catalog)

    created = client.post(PRODUCTS, json={"sku": "TSH-001", "image": IMAGE})

    assert (created.status_code, created.json()["image"]) == (201, IMAGE)
    assert client.get(f"{PRODUCTS}/TSH-001").json()["image"] == IMAGE
    assert client.get(PRODUCTS).json()["products"][0]["image"] == IMAGE


def test_the_image_is_set_replaced_and_removed_without_touching_the_attributes(client):
    other = {"url": "https://cdn.example.com/polera.webp", "alt": "Polera azul"}
    for image in (IMAGE, other):
        response = client.put(f"{PRODUCTS}/TSH-001/image", json=image)
        assert (response.status_code, response.json()) == (
            200,
            {"sku": "TSH-001", "attributes": {"color": "azul"}, "image": image},
        )

    for _ in range(2):  # quitarla otra vez no es un error
        removed = client.delete(f"{PRODUCTS}/TSH-001/image")
        assert (removed.status_code, removed.content) == (204, b"")
    assert client.get(f"{PRODUCTS}/TSH-001").json()["image"] is None


@pytest.mark.parametrize("method", ["put", "patch"])
def test_changing_the_attributes_keeps_the_image(client, method):
    client.put(f"{PRODUCTS}/TSH-001/image", json=IMAGE)

    response = client.request(
        method, f"{PRODUCTS}/TSH-001/attributes", json={"attributes": {"talla": "M"}}
    )

    assert response.json()["image"] == IMAGE


@pytest.mark.parametrize(
    ("change", "error", "detail"),
    [
        (
            {"url": "/assets/products/jacket.svg"},
            "InvalidCatalogProductError",
            "image.url: debe ser una imagen WebP y terminar en .webp: "
            "'/assets/products/jacket.svg'",
        ),
        (
            {"url": "http://cdn.example.com/a.webp"},
            "InvalidCatalogProductError",
            "image.url: debe ser una URL https o una ruta del panel, de hasta 500 caracteres: "
            "'http://cdn.example.com/a.webp'",
        ),
        (
            {"alt": " "},
            "InvalidCatalogProductError",
            "image.alt: debe tener de 1 a 200 caracteres visibles: ' '",
        ),
        ({"alt": None}, "InvalidRequestError", "body.alt: Input should be a valid string"),
        ({"ancho": 1}, "InvalidRequestError", "body.ancho: Extra inputs are not permitted"),
    ],
)
def test_an_invalid_image_answers_422_and_changes_nothing(client, change, error, detail):
    client.put(f"{PRODUCTS}/TSH-001/image", json=IMAGE)

    response = client.put(f"{PRODUCTS}/TSH-001/image", json={**IMAGE, **change})

    assert (response.status_code, response.json()) == (422, {"error": error, "detail": detail})
    assert client.get(f"{PRODUCTS}/TSH-001").json()["image"] == IMAGE


def test_the_image_of_an_absent_product(client):
    answers = [
        client.put(f"{PRODUCTS}/MUG-002/image", json=IMAGE),
        client.delete(f"{PRODUCTS}/MUG-002/image"),
    ]
    assert [(a.status_code, a.json()["error"]) for a in answers] == [
        (404, "CatalogProductNotFoundError")
    ] * 2
