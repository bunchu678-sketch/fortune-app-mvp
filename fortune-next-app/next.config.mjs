/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    // This surface serves pages. The public ingress owns its API routes.
    if (process.env.FORTUNE_DEPLOYMENT_SURFACE === "admin") return [];

    return [
      {
        source: "/api/:path*",
        destination: `${process.env.FORTUNE_API_ORIGIN || "http://127.0.0.1:8765"}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
