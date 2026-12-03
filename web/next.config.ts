import type { NextConfig } from "next";
import {execFileSync} from "node:child_process";
import {existsSync} from "node:fs";
import path from "node:path";
let root = process.cwd();
while (!existsSync(path.join(root,"backend/platform_app/release.py")) && path.dirname(root)!==root) root=path.dirname(root);
const build = existsSync(path.join(root,"backend/platform_app/release.py"))
  ? execFileSync(process.platform === "win32" ? "python" : "python3",[path.join(root,"backend/platform_app/release.py"),process.cwd()],{encoding:"utf8"}).trim()
  : process.env.PLATFORM_BUILD_ID || "unidentified";

const config: NextConfig = {
  devIndicators: false,
  env: {NEXT_PUBLIC_PLATFORM_BUILD: build},
  generateBuildId: async () => build,
  output: "standalone",
  poweredByHeader: false,
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${process.env.API_ORIGIN || "http://127.0.0.1:8000"}/:path*` }];
  },
};

export default config;
