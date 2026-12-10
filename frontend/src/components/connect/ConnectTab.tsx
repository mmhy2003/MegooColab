"use client";

import { useState } from "react";

import { ClientSetupStep } from "@/components/connect/ClientSetupStep";
import { CreateTokenStep } from "@/components/connect/CreateTokenStep";
import { RuleBlockStep } from "@/components/connect/RuleBlockStep";
import { TestConnectionStep } from "@/components/connect/TestConnectionStep";

/** Connect your IDE. The fresh token lives in this component only: leaving or reloading the tab drops it. */
export function ConnectTab() {
  const [created, setCreated] = useState<{ secret: string; tokenId: string } | null>(null);
  const secret = created?.secret ?? null;
  return (
    <div className="space-y-4">
      <CreateTokenStep secret={secret} onCreated={(s, token) => setCreated({ secret: s, tokenId: token.id })} />
      <ClientSetupStep secret={secret} />
      <TestConnectionStep createdId={created?.tokenId ?? null} />
      <RuleBlockStep />
    </div>
  );
}
