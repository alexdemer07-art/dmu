import type { Metadata, Viewport } from "next";
import "@fontsource-variable/manrope";
import "./style.css";
import "./wave.css";

export const metadata: Metadata = {
  title: "DMU",
  manifest: "/manifest.webmanifest",
  icons: { icon: "/icons/icon-192.png", apple: "/icons/icon-180.png" },
  appleWebApp: {
    capable: true,
    title: "DMU",
    statusBarStyle: "black-translucent",
  },
  referrer: "no-referrer",
};
export const viewport: Viewport = {
  themeColor: "#100f12",
  viewportFit: "cover",
  width: "device-width",
  initialScale: 1,
};
export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ru">
      <body>{children}</body>
    </html>
  );
}
