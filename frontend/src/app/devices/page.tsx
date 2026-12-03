import Link from "next/link";
import { useTranslations } from "next-intl";
import { getTranslations } from "next-intl/server";
import { Container } from "@/components/container";
import { Tag } from "@/components/ui/tag";
import { RefreshOnInterval } from "@/features/devices/refresh-on-interval";
import { listDevices } from "@/lib/api/queries";
import type { Device } from "@/lib/api/types";

export async function generateMetadata() {
  return { title: (await getTranslations("devices"))("title") };
}

export default async function DevicesPage() {
  const devices = await listDevices();
  return (
    <Container className="flex flex-col gap-8 py-10">
      <RefreshOnInterval seconds={5} />
      <DeviceList devices={devices} />
    </Container>
  );
}

function DeviceList({ devices }: { devices: Device[] }) {
  const t = useTranslations("devices");
  return (
    <>
      <div className="flex flex-col gap-2">
        <h1 className="text-4xl font-light">{t("title")}</h1>
        <p className="max-w-2xl text-ink-muted">{t("lead")}</p>
      </div>
      {devices.length === 0 ? (
        <div className="flex flex-col gap-2 border-t border-line py-12">
          <p className="text-xl font-light">{t("noneTitle")}</p>
          <p className="text-ink-muted">{t("noneText")}</p>
        </div>
      ) : (
        <ul className="grid gap-px bg-line sm:grid-cols-2 lg:grid-cols-3">
          {devices.map((device) => (
            <li key={device.id}>
              <Link
                href={`/devices/${encodeURIComponent(device.id)}`}
                className="flex h-full flex-col gap-3 bg-layer p-4 outline-none hover:bg-layer-hover focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus"
              >
                <span className="font-mono text-lg">{device.id}</span>
                <Tag color={device.controllable ? "green" : "gray"}>
                  {device.controllable ? t("real") : t("simulated")}
                </Tag>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
