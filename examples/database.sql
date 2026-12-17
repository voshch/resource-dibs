CREATE DATABASE IF NOT EXISTS dibs;
CREATE USER IF NOT EXISTS 'dibs'@'localhost' IDENTIFIED VIA unix_socket;
GRANT SELECT ON dibs.* TO 'dibs'@'localhost';
GRANT INSERT, UPDATE ON dibs.bookings TO 'dibs'@'localhost';
GRANT INSERT ON dibs.decisions TO 'dibs'@'localhost';
