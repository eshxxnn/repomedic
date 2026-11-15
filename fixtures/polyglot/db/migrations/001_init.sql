CREATE TABLE users (id int primary key, email text);
CREATE INDEX idx ON users(email);
INSERT INTO users VALUES (1, 'a');
UPDATE users SET email = 'b' WHERE id = 1;
DELETE FROM users WHERE id = 2;
