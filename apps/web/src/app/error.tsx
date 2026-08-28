"use client";

/** 捕获工作台渲染错误，并提供不丢失浏览器状态的重试入口。 */
export default function ErrorPage({ reset }: { error: Error; reset: () => void }) {
  return (
    <main className="error-page">
      <p className="eyebrow">CreatorOS</p>
      <h1>工作台暂时无法加载</h1>
      <p>请确认 API 与数据库已经启动，然后重试。</p>
      <button className="button button-primary" onClick={reset} type="button">
        重新加载
      </button>
    </main>
  );
}
