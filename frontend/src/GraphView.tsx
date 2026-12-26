import { useEffect, useState, useRef } from 'react';
import ForceGraph2D from 'react-force-graph-2d';
import { API } from './api';

interface Node {
  id: string;
  name: string;
  group: string;
  description: string;
}

interface Link {
  source: string;
  target: string;
  label: string;
  description: string;
}

interface GraphData {
  nodes: Node[];
  links: Link[];
}

interface GraphViewProps {
  onNodeDrop?: (node: Node) => void;
}

export function GraphView({ onNodeDrop }: GraphViewProps) {
  const [data, setData] = useState<GraphData>({ nodes: [], links: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [dimensions, setDimensions] = useState({ width: 800, height: 600 });
  const mousePos = useRef({ x: 0, y: 0 });
  const graphRef = useRef<any>(undefined);
  const fitted = useRef(false);

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      mousePos.current = { x: e.clientX, y: e.clientY };
    };
    // Touch screens send no mousemove while a node is being dragged
    const handleTouchMove = (e: TouchEvent) => {
      const t = e.touches[0];
      if (t) mousePos.current = { x: t.clientX, y: t.clientY };
    };
    window.addEventListener('mousemove', handleMouseMove, { capture: true });
    window.addEventListener('touchmove', handleTouchMove, { capture: true, passive: true });
    return () => {
      window.removeEventListener('mousemove', handleMouseMove, { capture: true });
      window.removeEventListener('touchmove', handleTouchMove, { capture: true });
    };
  }, []);

  useEffect(() => {
    const token = localStorage.getItem('token');
    fetch(`${API}/graph`, {
      headers: token ? { 'Authorization': `Bearer ${token}` } : {}
    })
      .then(res => {
        if (!res.ok) throw new Error('Failed to fetch graph data');
        return res.json();
      })
      .then(graphData => {
        setData(graphData);
        setLoading(false);
      })
      .catch(err => {
        console.error(err);
        setError(err.message);
        setLoading(false);
      });
  }, []);

  // Fit the canvas to its box. The box exists only once the graph has loaded.
  const hasGraph = !loading && !error && data.nodes.length > 0;
  useEffect(() => {
    const box = containerRef.current;
    if (!hasGraph || !box) return;
    const fit = () => setDimensions({ width: box.clientWidth, height: box.clientHeight });
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(box);
    return () => observer.disconnect();
  }, [hasGraph]);

  const smallBox = dimensions.width < 600;

  if (loading) {
    return (
      <div className="graph-state">
        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-[#bb86fc]"></div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="graph-state">
        <svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="mb-2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
        <p>Error loading knowledge graph: {error}</p>
      </div>
    );
  }

  if (data.nodes.length === 0) {
    return (
      <div className="graph-state">
        <svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="mb-4 text-zinc-600"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg>
        <p className="mb-2">Your Knowledge Graph is empty.</p>
        <p className="text-sm text-zinc-500 max-w-md text-center">Upload documents with clear entities (people, organizations, locations) and they will automatically appear here as an interconnected web.</p>
      </div>
    );
  }

  return (
    <div ref={containerRef} style={{ position: 'absolute', inset: 0, overflow: 'hidden' }}>
      <ForceGraph2D
        ref={graphRef}
        cooldownTime={smallBox ? 2500 : 15000}
        onEngineStop={() => {
          // In a small box part of the graph can start outside the view: show all of it once
          if (fitted.current || !smallBox) return;
          fitted.current = true;
          graphRef.current?.zoomToFit(400, 45);
        }}
        width={dimensions.width}
        height={dimensions.height}
        graphData={data}
        nodeLabel="name"
        nodeAutoColorBy="group"
        linkLabel="label"
        linkDirectionalArrowLength={3.5}
        linkDirectionalArrowRelPos={1}
        onNodeClick={(node) => {
          // On a touch screen a tap is easier than dragging a node to the chat box
          if (window.matchMedia('(pointer: coarse)').matches) onNodeDrop?.(node as any);
        }}
        onNodeDragEnd={(node) => {
          // Check if node was dropped over the chat input area
          // Use elementsFromPoint to bypass any invisible D3 drag capture layers
          const targets = document.elementsFromPoint(mousePos.current.x, mousePos.current.y);
          const isOverChat = targets.some(target => target.closest('.input-bar-container') || target.closest('.chat-ta'));
          if (isOverChat) {
            onNodeDrop?.(node as any);
          }
        }}
        nodeCanvasObject={(node: any, ctx, globalScale) => {
          const label = node.name;
          // Scale node font size based on centrality_score (node.val)
          const baseSize = 10 + (node.val || 1) * 1.5; 
          const fontSize = baseSize / globalScale;
          ctx.font = `${fontSize}px Sans-Serif`;
          const textWidth = ctx.measureText(label).width;
          const bckgDimensions = [textWidth, fontSize].map(n => n + fontSize * 0.2);

          ctx.fillStyle = 'rgba(18, 18, 18, 0.8)';
          ctx.fillRect(node.x - bckgDimensions[0] / 2, node.y - bckgDimensions[1] / 2, bckgDimensions[0], bckgDimensions[1]);

          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillStyle = node.color || '#bb86fc';
          ctx.fillText(label, node.x, node.y);

          node.__bckgDimensions = bckgDimensions;
        }}
        nodePointerAreaPaint={(node: any, color, ctx) => {
          ctx.fillStyle = color;
          const bckgDimensions = node.__bckgDimensions;
          bckgDimensions && ctx.fillRect(node.x - bckgDimensions[0] / 2, node.y - bckgDimensions[1] / 2, bckgDimensions[0], bckgDimensions[1]);
        }}
      />
    </div>
  );
}
