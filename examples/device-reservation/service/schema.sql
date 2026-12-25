CREATE TABLE device (
    name TEXT PRIMARY KEY
);
CREATE TABLE booking (
    device TEXT REFERENCES device(name),
    slot TEXT NOT NULL,
    PRIMARY KEY (device, slot)
);
