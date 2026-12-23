import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker image (node server.js, no node_modules copy).
  output: "standalone",
  poweredByHeader: false,
};

export default nextConfig;
