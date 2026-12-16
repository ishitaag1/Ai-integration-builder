import { Suspense } from "react";

import { PageSkeleton } from "@/components/common";

import { IntegrationFrame } from "./integration-frame";

export default function Layout({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <IntegrationFrame>{children}</IntegrationFrame>
    </Suspense>
  );
}
