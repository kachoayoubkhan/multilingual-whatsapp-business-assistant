const fs = require("node:fs");
const path = require("node:path");
const location = ".next/static";
const hits = fs.readdirSync(location, {recursive:true})
  .filter(x => x.endsWith(".js"))
  .filter(x => fs.readFileSync(path.join(location,x),"utf8").includes("FICTIONAL-STOCK-MARKER"));
console.log("FICTIONAL-STOCK-MARKER in .next/static/**/*.js");
console.log("Matching browser files:",hits.length);
if (hits.length) console.log(hits[0]);
