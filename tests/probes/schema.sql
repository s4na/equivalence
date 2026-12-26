-- Matching baseline counts hide a change in the source of the result.
CREATE TABLE visits (
  id INT PRIMARY KEY,
  group_id INT NOT NULL,
  active INT NOT NULL
) ENGINE=InnoDB;
CREATE TABLE badges LIKE visits;
INSERT INTO visits VALUES (1, 7, 1), (2, 7, 0);
INSERT INTO badges VALUES (1, 7, 1), (2, 7, 0);

CREATE TABLE counters (
  id INT PRIMARY KEY,
  total INT NOT NULL
) ENGINE=InnoDB;
INSERT INTO counters VALUES (2, 0);

CREATE TABLE flags (
  id INT PRIMARY KEY,
  visible INT NULL
) ENGINE=InnoDB;
INSERT INTO flags VALUES (1, 2);

-- A sparse cursor, another group and a partial final page.
CREATE TABLE deliveries LIKE visits;
INSERT INTO deliveries VALUES (3, 7, 0), (4, 8, 0), (5, 7, 0), (8, 7, 0),
  (9, 7, 0), (11, 7, 0), (16, 7, 0), (20, 7, 0);
ALTER TABLE deliveries ADD confirmed INT NOT NULL DEFAULT 0;
