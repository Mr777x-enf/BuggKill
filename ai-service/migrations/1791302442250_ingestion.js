import { readFileSync } from "node:fs";

export const up = (pgm) => pgm.sql(readFileSync(
    new URL("./1791302442250_ingestion.sql", import.meta.url), "utf8"
));

export const down = (pgm) => {
    pgm.dropTable("staged_chunks");
    pgm.dropTable("ingestion_jobs");
};
