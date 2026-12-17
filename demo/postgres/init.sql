CREATE TABLE products (
    id    SERIAL PRIMARY KEY,
    name  TEXT NOT NULL,
    price NUMERIC(10, 2) NOT NULL,
    stock INTEGER NOT NULL CHECK (stock >= 0)
);

CREATE TABLE orders (
    id         SERIAL PRIMARY KEY,
    ref        UUID NOT NULL UNIQUE,
    product_id INTEGER NOT NULL REFERENCES products (id),
    qty        INTEGER NOT NULL,
    amount     NUMERIC(10, 2) NOT NULL,
    payment_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Large stock so the demo can run for days without selling out.
INSERT INTO products (name, price, stock)
SELECT 'product-' || i, (5 + i * 2.5)::numeric(10, 2), 100000000
FROM generate_series(1, 20) AS i;
