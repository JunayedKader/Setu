"""factory_boy factories for every model.

Factories write rows directly, bypassing services. That's fine for arranging test data; the
behaviour under test always goes through services.
"""

from datetime import timedelta

import factory
from django.utils import timezone

from apps.accounts.models import Address, User
from apps.cart.models import Cart, CartItem
from apps.catalog.models import Category, Product, ProductImage, Variant
from apps.inventory.models import StockAdjustment, StockReservation
from apps.orders.models import Order, OrderItem, OrderStatusEvent
from apps.payments.models import Payment, PaymentEvent, Provider


class UserFactory(factory.django.DjangoModelFactory[User]):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user{n}@example.com")
    password = factory.django.Password("correct-horse-battery")
    email_verified = True
    role = User.Role.CUSTOMER


class AddressFactory(factory.django.DjangoModelFactory[Address]):
    class Meta:
        model = Address

    user = factory.SubFactory(UserFactory)
    name = "Rahim Uddin"
    phone = "01711000000"
    address_line = "House 1, Road 2"
    area = "Dhanmondi"
    district = "Dhaka"


class CategoryFactory(factory.django.DjangoModelFactory[Category]):
    class Meta:
        model = Category

    name = factory.Sequence(lambda n: f"Category {n}")
    slug = factory.Sequence(lambda n: f"category-{n}")


class ProductFactory(factory.django.DjangoModelFactory[Product]):
    class Meta:
        model = Product

    name = factory.Sequence(lambda n: f"Product {n}")
    slug = factory.Sequence(lambda n: f"product-{n}")
    description = "A product."
    category = factory.SubFactory(CategoryFactory)


class ProductImageFactory(factory.django.DjangoModelFactory[ProductImage]):
    class Meta:
        model = ProductImage

    product = factory.SubFactory(ProductFactory)
    image = factory.django.ImageField(width=10, height=10)
    alt_text = "Product photo"


class VariantFactory(factory.django.DjangoModelFactory[Variant]):
    class Meta:
        model = Variant

    product = factory.SubFactory(ProductFactory)
    sku = factory.Sequence(lambda n: f"SKU-{n:05d}")
    attributes = factory.LazyFunction(lambda: {"size": "M"})
    price_paisa = 125_000  # ৳1,250
    stock = 10


class CartFactory(factory.django.DjangoModelFactory[Cart]):
    class Meta:
        model = Cart

    user = factory.SubFactory(UserFactory)


class CartItemFactory(factory.django.DjangoModelFactory[CartItem]):
    class Meta:
        model = CartItem

    cart = factory.SubFactory(CartFactory)
    variant = factory.SubFactory(VariantFactory)
    quantity = 1


class OrderFactory(factory.django.DjangoModelFactory[Order]):
    class Meta:
        model = Order

    number = factory.Sequence(lambda n: f"SETU-2026-{900000 + n:06d}")
    status = Order.Status.PENDING_PAYMENT
    payment_method = Order.PaymentMethod.ONLINE
    contact_email = "guest@example.com"
    contact_phone = "01711000000"
    subtotal_paisa = 125_000
    shipping_paisa = 6_000
    total_paisa = factory.LazyAttribute(lambda o: o.subtotal_paisa + o.shipping_paisa)
    shipping_address = factory.LazyFunction(
        lambda: {"name": "Rahim", "area": "Dhanmondi", "district": "Dhaka"}
    )


class OrderItemFactory(factory.django.DjangoModelFactory[OrderItem]):
    class Meta:
        model = OrderItem

    order = factory.SubFactory(OrderFactory)
    variant = factory.SubFactory(VariantFactory)
    product_name = factory.LazyAttribute(lambda o: o.variant.product.name)
    sku = factory.LazyAttribute(lambda o: o.variant.sku)
    unit_price_paisa = factory.LazyAttribute(lambda o: o.variant.price_paisa)
    quantity = 1


class OrderStatusEventFactory(factory.django.DjangoModelFactory[OrderStatusEvent]):
    class Meta:
        model = OrderStatusEvent

    order = factory.SubFactory(OrderFactory)
    from_status = ""
    to_status = Order.Status.PENDING_PAYMENT
    actor = "customer"
    reason = "order placed"


class StockReservationFactory(factory.django.DjangoModelFactory[StockReservation]):
    class Meta:
        model = StockReservation

    order = factory.SubFactory(OrderFactory)
    variant = factory.SubFactory(VariantFactory)
    quantity = 1
    expires_at = factory.LazyFunction(lambda: timezone.now() + timedelta(minutes=15))


class StockAdjustmentFactory(factory.django.DjangoModelFactory[StockAdjustment]):
    class Meta:
        model = StockAdjustment

    variant = factory.SubFactory(VariantFactory)
    delta = 5
    reason = "restock"
    actor = "staff@example.com"


class PaymentFactory(factory.django.DjangoModelFactory[Payment]):
    class Meta:
        model = Payment

    order = factory.SubFactory(OrderFactory)
    provider = Provider.FAKE
    provider_txn_id = factory.Sequence(lambda n: f"txn-{n:06d}")
    amount_paisa = factory.LazyAttribute(lambda o: o.order.total_paisa)


class PaymentEventFactory(factory.django.DjangoModelFactory[PaymentEvent]):
    class Meta:
        model = PaymentEvent

    payment = factory.SubFactory(PaymentFactory)
    provider = Provider.FAKE
    provider_event_id = factory.Sequence(lambda n: f"evt-{n:06d}")
    signature_valid = True
    payload = factory.LazyFunction(lambda: {"status": "succeeded"})
