import { createServer } from "node:http";
import { readFileSync } from "node:fs";
const html = readFileSync("dist/index.html");
const js = readFileSync("dist/index.js");
createServer(async (req,res) => {
  if (req.url === "/" || req.url === "/index.js") {
    const script = req.url === "/index.js";
    res.setHeader("Content-Type", (script ? "text/javascript" : "text/html") + "; charset=utf-8");
    return res.end(script ? js : html);
  }
  if (!["/devices","/bookings"].includes(req.url)) return res.writeHead(404).end();
  try {
    const data = [];
    for await (const part of req) data.push(part);
    const response = await fetch(process.env.WF_SERVICE_URL + req.url, {
      method:req.method, headers:{"Content-Type":"application/json"},
      body:data.length ? Buffer.concat(data) : undefined
    });
    res.writeHead(response.status, {"Content-Type":"application/json"});
    res.end(await response.text());
  } catch {
    res.writeHead(502).end();
  }
}).listen(Number(process.env.PORT),"127.0.0.1");
