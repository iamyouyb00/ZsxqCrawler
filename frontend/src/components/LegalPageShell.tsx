'use client';

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import ProductShell from '@/components/ProductShell';

export interface LegalSection {
  heading: string;
  paragraphs?: string[];
  bullets?: string[];
}

interface LegalPageShellProps {
  title: string;
  description: string;
  updatedAt: string;
  notice?: string;
  sections: LegalSection[];
}

export default function LegalPageShell({
  title,
  description,
  updatedAt,
  notice,
  sections,
}: LegalPageShellProps) {
  return (
    <ProductShell title={title} description={description}>
      <div className="mx-auto max-w-3xl space-y-4">
        <Card>
          <CardHeader className="border-b">
            <CardTitle className="text-lg">{title}</CardTitle>
            <p className="text-xs text-muted-foreground">更新日期：{updatedAt}</p>
          </CardHeader>
          <CardContent className="space-y-6 pt-6 text-sm leading-7">
            {notice && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
                {notice}
              </div>
            )}
            {sections.map((section, index) => (
              <section key={`${section.heading}-${index}`}>
                <h2 className="mb-2 font-semibold text-foreground">
                  {index + 1}. {section.heading}
                </h2>
                {section.paragraphs?.map((text, i) => (
                  <p key={i} className="mb-2 text-muted-foreground">{text}</p>
                ))}
                {section.bullets && section.bullets.length > 0 && (
                  <ul className="list-disc space-y-1 pl-6 text-muted-foreground">
                    {section.bullets.map((text, i) => (
                      <li key={i}>{text}</li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </CardContent>
        </Card>
      </div>
    </ProductShell>
  );
}
