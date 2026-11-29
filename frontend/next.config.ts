import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 静态导出，供 Electron 内置的本地 HTTP 服务托管
  output: "export",
  trailingSlash: true,
  images: {
    unoptimized: true,
  },
  turbopack: {
    root: process.cwd(),
  },
};

export default nextConfig;
