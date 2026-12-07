package com.example.base;

import java.io.IOException;
import java.io.InputStream;
import java.util.Properties;

/** Reads src/test/resources/config.properties. A -Dkey=value on the command line overrides a value. */
public final class Config {
    private static final Properties PROPS = new Properties();

    static {
        try (InputStream in = Config.class.getClassLoader().getResourceAsStream("config.properties")) {
            if (in != null) PROPS.load(in);
        } catch (IOException e) {
            throw new RuntimeException("Could not read config.properties", e);
        }
    }

    private Config() {}

    public static String get(String key) {
        String value = System.getProperty(key, PROPS.getProperty(key, ""));
        return value == null ? "" : value.trim();
    }

    public static String securityToken() {
        String token = System.getenv("PERFECTO_TOKEN");
        if (token == null || token.isBlank()) {
            throw new IllegalStateException(
                "PERFECTO_TOKEN environment variable is not set. See README.md, step 3.");
        }
        return token;
    }
}
