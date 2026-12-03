import { ArrowLeft } from "@carbon/icons-react";
import Link from "next/link";
import { getTranslations } from "next-intl/server";
import { Container } from "@/components/container";
import { DevicePanel } from "@/features/devices/device-panel";
import { isOperator } from "@/lib/api/operator";
import { listFirmware } from "@/lib/api/queries";

export async function generateMetadata({ params }: PageProps<"/devices/[id]">) {
  return { title: (await params).id };
}

export default async function DevicePage({
  params,
}: PageProps<"/devices/[id]">) {
  const { id } = await params;
  const [operator, firmware, t] = await Promise.all([
    isOperator(),
    listFirmware(),
    getTranslations("devices"),
  ]);
  return (
    <Container className="flex flex-col gap-6 py-10">
      <Link
        href="/devices"
        className="flex w-fit items-center gap-2 text-interactive hover:underline"
      >
        <ArrowLeft size={16} aria-hidden /> {t("back")}
      </Link>
      <DevicePanel
        deviceId={decodeURIComponent(id)}
        operator={operator}
        firmware={firmware}
      />
    </Container>
  );
}
