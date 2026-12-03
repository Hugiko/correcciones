"""Documento LaTeX de ejemplo (diagnóstico del servidor y tests): usa TikZ, pgfplots, tcolorbox y siunitx."""
from .prompts import PREAMBLE

SAMPLE_BODY = r"""
\begin{document}
% NOTA_GLOBAL: 5/10
\begin{center}{\Large\bfseries Corrección: \titulotarea}\\[2pt] Alumno/a: \nombrealumno\end{center}
\section{Enunciado}
Calcula la velocidad media de un móvil que recorre \SI{100}{m} en \SI{20}{s}.
\section{Solución paso a paso}
\begin{cajasolucion} $v = \dfrac{\Delta x}{\Delta t} = \dfrac{100}{20} = \SI{5}{m/s}$ \end{cajasolucion}
\begin{center}
\begin{tikzpicture}
  \draw[->] (0,0) -- (4,0) node[right] {$x$};
  \fill[blue] (0,0) circle (2pt) node[below] {$A$};
  \fill[red] (3,0) circle (2pt) node[below] {$B$};
\end{tikzpicture}
\end{center}
\begin{tikzpicture}
  \begin{axis}[width=7cm, xlabel={$t$ (s)}, ylabel={$x$ (m)}]
    \addplot coordinates {(0,0) (10,50) (20,100)};
    \addplot[domain=0:20, dashed] {5*x};
  \end{axis}
\end{tikzpicture}
\section{Análisis de tu entrega}
\begin{cajaacierto} Has planteado bien la fórmula. \end{cajaacierto}
\begin{cajaerror} En el paso 2 dividiste $20/100$ en lugar de $100/20$. \end{cajaerror}
\section{Resumen y puntuación}
\begin{tabular}{lcc}\toprule Apartado & Nota & Máx.\\\midrule a) & 5 & 10\\\bottomrule\end{tabular}
\begin{cajaconsejo} Comprueba siempre las unidades del resultado. \end{cajaconsejo}
\end{document}
"""

SAMPLE_TEX = PREAMBLE + "\n" + SAMPLE_BODY
