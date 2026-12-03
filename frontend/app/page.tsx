"use client";

import dynamic from "next/dynamic";

const CallLab = dynamic(() => import("@/components/CallLab"), { ssr: false });

export default function HomePage() {
  return <CallLab />;
}
