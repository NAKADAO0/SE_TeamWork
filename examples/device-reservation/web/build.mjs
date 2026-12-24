import { stripTypeScriptTypes } from "node:module";
import { readFileSync, writeFileSync, mkdirSync, copyFileSync } from "node:fs";
mkdirSync("dist", {recursive:true});
writeFileSync("dist/index.js", stripTypeScriptTypes(readFileSync("index.ts", "utf8")));
copyFileSync("index.html", "dist/index.html");
