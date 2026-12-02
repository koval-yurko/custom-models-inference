// swagger-ui-dist has no types. Only the calls in docs.ts are typed.
declare module "swagger-ui-dist/swagger-ui-es-bundle.js" {
  const SwaggerUIBundle: (options: Record<string, unknown>) => { preauthorizeApiKey: (name: string, key: string) => void };
  export default SwaggerUIBundle;
}
