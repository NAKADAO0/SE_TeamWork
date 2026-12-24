CREATE TABLE device (
    id INT PRIMARY KEY AUTO_INCREMENT,
    name VARCHAR(100) UNIQUE NOT NULL
);
CREATE TABLE booking (
    device_id INT NOT NULL,
    slot VARCHAR(20) NOT NULL,
    PRIMARY KEY (device_id, slot),
    FOREIGN KEY (device_id) REFERENCES device(id)
);
CREATE TABLE notice (
    event_key VARCHAR(80) PRIMARY KEY,
    revision INT NOT NULL
);
