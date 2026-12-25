CREATE TABLE catalog_state (
  id INT PRIMARY KEY CHECK (id = 1),
  revision BIGINT NOT NULL,
  published BIGINT NOT NULL,
  CHECK (published BETWEEN 0 AND revision)
);
INSERT INTO catalog_state VALUES (1, 1, 0);

CREATE TABLE brands (
  id INT PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  engraving BOOLEAN NOT NULL
);

CREATE TABLE products (
  id INT PRIMARY KEY,
  brand_id INT NOT NULL,
  engraving BOOLEAN,
  name VARCHAR(100) NOT NULL,
  category VARCHAR(32) NOT NULL,
  price INT NOT NULL CHECK (price > 0),
  stock INT NOT NULL DEFAULT 0 CHECK (stock >= 0),
  FOREIGN KEY (brand_id) REFERENCES brands(id)
);

CREATE TABLE variants (
  id INT PRIMARY KEY,
  product_id INT NOT NULL,
  size VARCHAR(8) NOT NULL,
  ruling VARCHAR(12) NOT NULL,
  stock INT NOT NULL CHECK (stock >= 0),
  UNIQUE KEY (product_id, size, ruling),
  FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE members (
  id INT PRIMARY KEY,
  tier ENUM('standard', 'gold') NOT NULL
);

CREATE TABLE reviews (
  id INT PRIMARY KEY,
  product_id INT NOT NULL,
  rating INT NOT NULL CHECK (rating BETWEEN 1 AND 5),
  body VARCHAR(300) NOT NULL,
  FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE favorites (
  member_id INT NOT NULL,
  product_id INT NOT NULL,
  PRIMARY KEY (member_id, product_id),
  FOREIGN KEY (member_id) REFERENCES members(id),
  FOREIGN KEY (product_id) REFERENCES products(id)
);

CREATE TABLE cart_items (
  member_id INT NOT NULL,
  product_id INT NOT NULL,
  quantity INT NOT NULL CHECK (quantity BETWEEN 1 AND 99),
  PRIMARY KEY (member_id, product_id),
  FOREIGN KEY (member_id) REFERENCES members(id),
  FOREIGN KEY (product_id) REFERENCES products(id)
);

-- The browser uses 1 and 2. API checks use 3 and 4. Only 5 can edit prices.
INSERT INTO members VALUES (1, 'standard'), (2, 'gold'), (3, 'standard'), (4, 'gold'), (5, 'standard');
INSERT INTO brands VALUES (1, 'Folio', TRUE), (2, 'Linework', FALSE);

-- A NULL override inherits the brand setting. Explicit FALSE must survive.
INSERT INTO products (id, brand_id, engraving, name, category, price) VALUES
  (1, 1, NULL,  'Field Notebook',  'paper', 1250),
  (2, 1, FALSE, 'Grid Notebook',   'paper',  980),
  (3, 2, TRUE,  'Brass Pen',       'tools', 2600),
  (4, 2, NULL,  'Canvas Pouch',    'carry', 1980),
  (5, 1, FALSE, 'Pocket Notebook', 'paper',  630),
  (6, 2, NULL,  'Steel Ruler',     'tools',  850),
  (7, 2, NULL,  'Market Tote',     'carry', 3200),
  (8, 1, NULL,  'Weekly Planner',  'paper', 1750),
  (9, 2, NULL,  'Desk Scissors',   'tools', 2250);

-- Field Notebook has A5 stock and grid stock, but no stock of the A5 grid.
INSERT INTO variants VALUES
  (1,  1, 'A5', 'grid',  0),
  (2,  1, 'A5', 'plain', 5),
  (3,  1, 'B5', 'grid',  3),
  (4,  2, 'A5', 'grid',  2),
  (5,  2, 'B5', 'grid',  4),
  (6,  3, '',   '',      4),
  (7,  4, '',   '',      3),
  (8,  5, 'A5', 'plain', 0),
  (9,  6, '',   '',     12),
  (10, 7, '',   '',      5),
  (11, 8, 'B5', 'plain', 7),
  (12, 9, '',   '',      2);

-- Stock is fixed for this demo. The cart buys a product, not a particular variant.
UPDATE products p SET stock = (SELECT SUM(stock) FROM variants WHERE product_id = p.id);

INSERT INTO reviews VALUES
  (1, 1, 5, 'The binding lies flat.'),
  (2, 1, 4, 'A good size for field notes.'),
  (3, 2, 5, 'The grid is light enough to draw over.'),
  (4, 3, 4, 'Comfortably weighted.'),
  (5, 4, 5, 'Fits a small sketch kit.'),
  (6, 6, 4, 'Crisp markings.'),
  (7, 7, 5, 'The handles are sturdy.'),
  (8, 8, 5, 'Plenty of space for the weekend.'),
  (9, 9, 4, 'Cuts through thick paper.');
