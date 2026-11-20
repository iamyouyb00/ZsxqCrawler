import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // 静态导出，供 Electron 内置的本地 HTTP 服务托管
  output: "export",
  trailingSlash: true,
  images: {
    unoptimized: true,
  },
  eslint: {
    // 打包阶段不因本地 ESLint 插件环境问题阻塞构建；代码检查请单独执行 npm run lint
    ignoreDuringBuilds: true,
  },
};

export default nextConfig;
