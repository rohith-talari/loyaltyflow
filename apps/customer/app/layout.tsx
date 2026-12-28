import type { Metadata, Viewport } from "next";
import { MaintenanceGate } from "../components/MaintenanceGate";
import { PwaRegister } from "../components/PwaRegister";
import "./globals.css";

export const metadata: Metadata = {
  title: "LoyaltyFlow — Stamp Card",
  description: "Collect digital salon stamps, unlock permanent badges, and claim rewards.",
  appleWebApp: { capable: true, title: "LoyaltyCard", statusBarStyle: "black-translucent" },
  icons: { icon: "/icons/icon-192.png", apple: "/icons/apple-touch-icon.png" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#080808",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <head>
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="anonymous" />
        <link
          rel="stylesheet"
          href="https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600&family=Oswald:wght@500;600;700&display=swap"
        />
      </head>
      <body>
        <PwaRegister />
        <MaintenanceGate />
        {children}
      </body>
    </html>
  );
}
