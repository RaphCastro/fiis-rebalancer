import "./globals.css";
import type { ReactNode } from "react";

export const metadata = {
  title: "Rebalanceador de FIIs",
  description: "Carteira, aportes e assistente local.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="pt-BR">
      <body>{children}</body>
    </html>
  );
}
