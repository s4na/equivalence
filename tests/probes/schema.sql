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
