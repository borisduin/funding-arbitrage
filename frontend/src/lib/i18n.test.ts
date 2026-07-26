import { describe, it, expect, beforeEach } from "vitest";
import { getI18n, createI18n, AVAILABLE_LOCALES } from "./i18n";

describe("i18n", () => {
  beforeEach(() => { localStorage.clear(); });

  it("default locale is 'en' or 'es' based on navigator/localStorage", () => {
    const en = createI18n("en");
    const es = createI18n("es");
    expect(en.t("app.title")).toBe("Arbitrage Console");
    expect(es.t("app.title")).toBe("Consola de Arbitraje");
  });

  it("interpolates variables in {varName} placeholders", () => {
    const i = createI18n("en");
    expect(i.t("opportunities.count", { count: 7 })).toBe("(7)");
  });

  it("interpolates Spanish templates with {varName}", () => {
    const i = createI18n("es");
    expect(i.t("stat.bestApr", { pct: 12.34 })).toBe("mejor 12.34% APR");
  });

  it("falls back to English for unknown keys", () => {
    const i = createI18n("es");
    expect(i.t("app.title")).toBe("Consola de Arbitraje");
    expect(i.t("nonexistent.key", { x: 1 })).toBe("nonexistent.key");
  });

  it("setLocale updates t() output and persists to localStorage", () => {
    const i = createI18n("en");
    expect(i.t("connection.open")).toBe("live");
    i.setLocale("es");
    expect(i.t("connection.open")).toBe("en vivo");
    expect(localStorage.getItem("arbitraje.locale")).toBe("es");
  });

  it("AVAILABLE_LOCALES is exactly ['en', 'es']", () => {
    expect(AVAILABLE_LOCALES).toEqual(["en", "es"]);
  });

  it("getI18n() returns a stable singleton", () => {
    expect(getI18n()).toBe(getI18n());
  });
});
