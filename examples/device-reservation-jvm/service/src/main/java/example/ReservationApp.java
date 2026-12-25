package example;

import java.net.URI;
import java.sql.*;
import java.util.*;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@SpringBootApplication
@RestController
public class ReservationApp {
    private final StringRedisTemplate redis;

    public ReservationApp(StringRedisTemplate redis) {
        this.redis = redis;
    }

    public static void main(String[] args) {
        var app = new SpringApplication(ReservationApp.class);
        app.setDefaultProperties(Map.of("spring.data.redis.url", System.getenv("WF_CACHE_URL"),
                "spring.data.redis.timeout", "2s"));
        app.run(args);
    }

    static Connection database() throws SQLException {
        URI url = URI.create(System.getenv("WF_DB_URL"));
        String[] login = url.getUserInfo().split(":", 2);
        return DriverManager.getConnection("jdbc:mysql://" + url.getHost() + ":" + url.getPort()
                + url.getPath() + "?connectTimeout=3000&socketTimeout=5000", login[0], login[1]);
    }

    @GetMapping("/health")
    public Map<String, Boolean> health() throws SQLException {
        try (var db = database(); var query = db.prepareStatement("SELECT id FROM device LIMIT 1")) {
            query.executeQuery();
            redis.hasKey("health");
            return Map.of("ready", true);
        }
    }

    @GetMapping("/devices")
    public List<String> devices() throws SQLException {
        List<String> names = new ArrayList<>();
        try (var db = database(); var query = db.prepareStatement("SELECT name FROM device ORDER BY id");
             var rows = query.executeQuery()) {
            while (rows.next()) names.add(rows.getString(1));
        }
        return names;
    }

    record Device(String name) {}
    record Booking(String name, String slot) {}
    record Notice(String key, int revision, long expires) {}

    @PostMapping("/devices")
    @ResponseStatus(HttpStatus.CREATED)
    public Device publish(@RequestBody Device device) throws SQLException {
        try (var db = database(); var stmt = db.prepareStatement("INSERT INTO device(name) VALUES (?)")) {
            stmt.setString(1, device.name());
            stmt.executeUpdate();
            return device;
        } catch (SQLIntegrityConstraintViolationException duplicate) {
            throw new ResponseStatusException(HttpStatus.CONFLICT);
        }
    }

    @PostMapping("/bookings")
    @ResponseStatus(HttpStatus.CREATED)
    public Booking book(@RequestBody Booking booking) throws SQLException {
        try (var db = database(); var stmt = db.prepareStatement(
                "INSERT INTO booking(device_id,slot) SELECT id,? FROM device WHERE name=?")) {
            stmt.setString(1, booking.slot());
            stmt.setString(2, booking.name());
            if (stmt.executeUpdate() != 1) throw new ResponseStatusException(HttpStatus.NOT_FOUND);
            return booking;
        } catch (SQLIntegrityConstraintViolationException duplicate) {
            throw new ResponseStatusException(HttpStatus.CONFLICT);
        }
    }

    // Local callback fixture. The test clock is supplied by the mock adapter.
    @PostMapping("/notices")
    public Map<String,Object> notice(@RequestBody Notice event, @RequestHeader("X-WF-Time") long now)
            throws SQLException, com.fasterxml.jackson.core.JsonProcessingException {
        if (now >= event.expires()) return Map.of("state","expired","key",event.key());
        try (var db = database(); var stmt = db.prepareStatement(
                "INSERT INTO notice(event_key, revision) VALUES (?,?)")) {
            stmt.setString(1, event.key());
            stmt.setInt(2, event.revision());
            stmt.executeUpdate();
            redis.opsForValue().increment("applied:" + event.key());
            redis.convertAndSend("notice.applied", new com.fasterxml.jackson.databind.ObjectMapper().writeValueAsString(event.key()));
        } catch (SQLIntegrityConstraintViolationException duplicate) {
            // The event key is unique. Redelivery and older revisions are acknowledged.
        }
        return Map.of("state","applied","key",event.key());
    }

    @GetMapping("/notices/{id}")
    public Map<String,Object> stats(@PathVariable String id) throws SQLException {
        try (var db=database();var stmt=db.prepareStatement(
                "SELECT COUNT(*),MAX(revision) FROM notice WHERE event_key=?")) {
            stmt.setString(1,id);
            try (var rows=stmt.executeQuery()) {
                rows.next();
                String n=redis.opsForValue().get("applied:"+id);
                return Map.of("rows",rows.getInt(1),"revision",rows.getInt(2),
                        "effects",n==null ? 0 : Integer.parseInt(n));
            }
        }
    }
}
