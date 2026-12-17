import { useEffect, useRef } from 'react';
import { Transformer } from 'markmap-lib';
import { Markmap } from 'markmap-view';
import { Download, Maximize2, ZoomIn, ZoomOut, Copy, Image as ImageIcon } from 'lucide-react';

interface MarkmapViewerProps {
  markdown: string;
  title?: string;
  onTimeClick?: (timeStr: string) => void;
  onToast?: (msg: string) => void;
}

const transformer = new Transformer();

export function MarkmapViewer({ markdown, title = '思维导图', onTimeClick, onToast }: MarkmapViewerProps) {
  const svgRef = useRef<SVGSVGElement>(null);
  const mmRef = useRef<Markmap | null>(null);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || !markdown.trim()) return;
    svg.innerHTML = '';
    const { root } = transformer.transform(markdown);
    const mm = Markmap.create(svg, {
      duration: 280,
      maxWidth: 280,
      paddingX: 16,
      spacingVertical: 10,
      spacingHorizontal: 72,
      autoFit: true,
    }, root);
    mmRef.current = mm;

    const handleClick = (ev: MouseEvent) => {
      const target = ev.target as HTMLElement | null;
      if (!target || !onTimeClick) return;
      const node = target.closest('.markmap-foreign');
      if (!node) return;
      const text = node.textContent || '';
      const m = text.match(/(\d{1,2}:\d{2})/);
      if (m) onTimeClick(m[1]);
    };
    svg.addEventListener('click', handleClick);

    const timer = setTimeout(() => mm.fit(), 100);
    return () => {
      clearTimeout(timer);
      svg.removeEventListener('click', handleClick);
      mm.destroy();
      mmRef.current = null;
    };
  }, [markdown]);

  const exportSvg = () => {
    const svg = svgRef.current;
    if (!svg) return;
    const clone = svg.cloneNode(true) as SVGSVGElement;
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    const xml = new XMLSerializer().serializeToString(clone);
    const blob = new Blob([xml], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${title}-思维导图.svg`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    onToast?.('已导出 SVG 矢量思维导图');
  };

  const exportPng = () => {
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const w = Math.max(800, Math.round(rect.width || 1000));
    const h = Math.max(520, Math.round(rect.height || 560));
    const clone = svg.cloneNode(true) as SVGSVGElement;
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('width', String(w));
    clone.setAttribute('height', String(h));
    const xml = new XMLSerializer().serializeToString(clone);
    const img = new Image();
    const url = URL.createObjectURL(new Blob([xml], { type: 'image/svg+xml;charset=utf-8' }));
    img.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = w * 2;
      canvas.height = h * 2;
      const ctx = canvas.getContext('2d');
      if (ctx) {
        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.scale(2, 2);
        ctx.drawImage(img, 0, 0);
        canvas.toBlob((blob) => {
          if (!blob) return;
          const u = URL.createObjectURL(blob);
          const a = document.createElement('a');
          a.href = u;
          a.download = `${title}-思维导图.png`;
          a.click();
          setTimeout(() => URL.revokeObjectURL(u), 1000);
        }, 'image/png');
      }
      URL.revokeObjectURL(url);
      onToast?.('已导出高清 PNG 思维导图');
    };
    img.src = url;
  };

  const copyMd = async () => {
    try {
      await navigator.clipboard.writeText(markdown);
      onToast?.('已复制 Markdown 脑图大纲');
    } catch {
      onToast?.('复制失败，请手动选中导出');
    }
  };

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[#e6e3db] bg-[#faf9f6] px-3 py-2">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => mmRef.current?.rescale(1.2)}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ZoomIn className="h-3.5 w-3.5" /> 放大
          </button>
          <button
            type="button"
            onClick={() => mmRef.current?.rescale(0.82)}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ZoomOut className="h-3.5 w-3.5" /> 缩小
          </button>
          <button
            type="button"
            onClick={() => mmRef.current?.fit()}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <Maximize2 className="h-3.5 w-3.5" /> 居中适配
          </button>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={exportSvg}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <Download className="h-3.5 w-3.5" /> 导出 SVG
          </button>
          <button
            type="button"
            onClick={exportPng}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <ImageIcon className="h-3.5 w-3.5" /> 导出 PNG
          </button>
          <button
            type="button"
            onClick={copyMd}
            className="inline-flex items-center gap-1 rounded-lg border border-[#e6e3db] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#57534e] hover:border-[#d4522e] hover:text-[#d4522e]"
          >
            <Copy className="h-3.5 w-3.5" /> 复制大纲
          </button>
        </div>
      </div>

      <div
        className="markmap-container relative h-[540px] w-full overflow-hidden rounded-2xl border border-[#e6e3db] bg-white"
        style={{
          backgroundImage: 'radial-gradient(#d6d3ca 1px, transparent 1px)',
          backgroundSize: '20px 20px',
        }}
      >
        <svg ref={svgRef} className="h-full w-full" />
      </div>
      <p className="text-right text-xs text-[#78716c]">
        支持滚轮缩放、拖拽画布、点击节点圆点展开/折叠 · 点击带时间戳的节点可直跳课程全记录回听原声
      </p>
    </div>
  );
}
