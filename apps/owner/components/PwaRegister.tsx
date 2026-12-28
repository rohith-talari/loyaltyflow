"use client";
import { useEffect } from "react";
import { ownerPath } from "../lib/paths";

export function PwaRegister() {
  useEffect(() => {
    if (typeof window === "undefined" || !("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register(ownerPath("/sw.js")).catch(() => {});
  }, []);
  return null;
}
