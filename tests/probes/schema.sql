-- Matching baseline counts hide a change in the source of the result.
CREATE TABLE visits (
  id INT PRIMARY KEY,
  group_id INT NOT NULL,
  active INT NOT NULL
) ENGINE=InnoDB;
CREATE TABLE badges LIKE visits;
INSERT INTO visits VALUES (1, 7, 1), (2, 7, 0);
INSERT INTO badges VALUES (1, 7, 1), (2, 7, 0);
