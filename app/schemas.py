"""The quote schema: the exact shape the LLM must return, validated with Pydantic.

Every optional field is still required in the JSON, but may be null. That forces
the model to say "not in the document" explicitly instead of skipping the field.
"""

from datetime import date

from pydantic import BaseModel, Field


class QuoteItem(BaseModel):
    description: str = Field(description="Item description exactly as written in the quote.")
    quantity: float = Field(description="Quoted quantity.")
    unit: str | None = Field(description="Unit as written (pza, caja, piezas...). Null if not stated.")
    unit_price: float = Field(description="Price per unit exactly as written in the quote.")
    line_total: float | None = Field(description="Line amount as written. Null if not stated.")


class Quote(BaseModel):
    vendor_name: str = Field(description="Name of the company that issued the quote.")
    quote_number: str | None = Field(description="The vendor's quote number.")
    quote_date: date | None = Field(description="Quote date in ISO format YYYY-MM-DD.")
    request_reference: str | None = Field(description="The buyer's purchase request reference, if mentioned.")
    currency: str | None = Field(
        description="ISO 4217 code (USD, MXN...). Null if the document does not state it "
        "explicitly; a bare '$' sign is not enough."
    )
    prices_include_tax: bool | None = Field(description="True if unit prices already include tax (IVA).")
    items: list[QuoteItem] = Field(description="One entry per quoted product.")
    subtotal: float | None = Field(description="Amount before tax, as written. Null if not stated.")
    tax_amount: float | None = Field(description="Tax amount, as written. Null if not stated.")
    total: float | None = Field(description="Final total, as written.")
    lead_time_text: str | None = Field(description="Delivery time exactly as written.")
    lead_time_days: int | None = Field(
        description="Delivery time in days. If a range is given, use the maximum."
    )
    lead_time_business_days: bool | None = Field(
        description="True if the lead time is in business days (días hábiles), false if calendar "
        "days (días naturales), null if not stated."
    )
    payment_terms: str | None = Field(description="Payment terms exactly as written.")
    validity_days: int | None = Field(description="How many days the quote is valid.")
    warnings: list[str] = Field(
        description="Short notes in Spanish about ambiguous, missing or suspicious data. "
        "Empty list if none."
    )
