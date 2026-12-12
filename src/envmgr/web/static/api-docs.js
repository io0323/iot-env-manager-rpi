// /api/docs：同梱の Swagger UI で OpenAPI を表示する。
"use strict";

(() => {
  const target = document.getElementById("api-docs");
  const csrf = JSON.parse(document.body.getAttribute("hx-headers"));
  SwaggerUIBundle({
    domNode: target,
    url: target.dataset.openapi,
    validatorUrl: null, // 外の検証サービスへ定義を送らない
    persistAuthorization: false, // 入れた API トークンをブラウザに残さない
    // 画面のセッションで試すときの CSRF の検査（layout.html の hx-headers と同じ値）
    requestInterceptor: (request) => {
      Object.assign(request.headers, csrf);
      return request;
    },
  });
})();
