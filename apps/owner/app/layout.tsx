import type { Metadata, Viewport } from "next";
import { MaintenanceGate } from "../components/MaintenanceGate";
import { PwaRegister } from "../components/PwaRegister";
import { ownerPath } from "../lib/paths";
import "./globals.css";

export const metadata: Metadata = {
  title: "LoyaltyFlow — Owner Portal",
  description: "Live check-in feed, rotating QR display, customers, rewards, and salon settings.",
  appleWebApp: { capable: true, title: "SalonOwner", statusBarStyle: "black-translucent" },
  icons: { icon: ownerPath("/icons/icon-192.png"), apple: ownerPath("/icons/apple-touch-icon.png") },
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
      <body>
        <PwaRegister />
        <MaintenanceGate />
        {children}
      </body>
    </html>
  );
}
