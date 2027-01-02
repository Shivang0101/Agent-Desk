import "./globals.css";
import { connection } from "next/server";
import type { ReactNode } from "react";
import { Dialog } from "@/components/dialog";
import { Shell } from "@/components/shell";
import { ConfigProvider } from "@/lib/config";

const APP_NAME = () => process.env.APP_NAME ?? "Agent Desk";

export async function generateMetadata() {
  await connection();
  return { title: APP_NAME(), robots: { index: false } };
}

export default async function RootLayout({ children }: { children: ReactNode }) {
  await connection(); // read the environment at run time, not when the image is built
  const config = {
    appName: APP_NAME(),
    loginUrl: process.env.LOGIN_URL ?? "http://localhost:8080",
    clientId: process.env.OIDC_CLIENT_ID ?? "console",
    approvalsClientId: process.env.OIDC_APPROVALS_CLIENT_ID ?? "approvals",
    welcome: process.env.WELCOME === "true",
    choosePassword: process.env.CHOOSE_PASSWORD === "true",
    repoUrl: process.env.REPO_URL ?? "",
    author: { name: process.env.AUTHOR_NAME ?? "", github: process.env.AUTHOR_GITHUB ?? "", linkedin: process.env.AUTHOR_LINKEDIN ?? "" },
  };
  return (
    <html lang="en">
      <body>
        <ConfigProvider value={config}>
          <Shell>{children}</Shell>
          <Dialog />
        </ConfigProvider>
      </body>
    </html>
  );
}
