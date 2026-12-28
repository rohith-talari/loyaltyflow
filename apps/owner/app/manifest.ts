import type { MetadataRoute } from "next";
import { ownerPath } from "../lib/paths";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "LoyaltyFlow — Owner Portal",
    short_name: "SalonOwner",
    description: "Live check-in feed, 60-minute rotating QR kiosk, rewards, customers, and salon settings.",
    start_url: ownerPath("/dashboard"),
    scope: ownerPath("/") || "/",
    display: "standalone",
    background_color: "#080808",
    theme_color: "#080808",
    icons: [
      { src: ownerPath("/icons/icon-192.png"), sizes: "192x192", type: "image/png" },
      { src: ownerPath("/icons/icon-512.png"), sizes: "512x512", type: "image/png" },
      { src: ownerPath("/icons/maskable-512.png"), sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
