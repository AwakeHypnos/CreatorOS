import type { Metadata } from "next";
import { Inter, Noto_Sans_SC } from "next/font/google";
import type { ReactNode } from "react";

import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const notoSans = Noto_Sans_SC({ subsets: ["latin"], variable: "--font-noto" });

export const metadata: Metadata = {
  title: "CreatorOS · 有证据的内容闭环",
  description: "可解释、可审核、可恢复的跨平台内容运营工作台",
};

/** 提供全局字体、语义和页面元数据。 */
export default function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body className={`${inter.variable} ${notoSans.variable}`}>{children}</body>
    </html>
  );
}
