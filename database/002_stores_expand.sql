-- 002_stores_expand.sql — catálogo de lojas do extrator (KaBuM!, Terabyte, Pichau, AliExpress...).
--
-- Por que existe: `urls.store_for_host()` só reconhece um domínio que esteja na tabela `stores`
-- (é de lá que sai `cache.domain_map`). Domínio fora da tabela continua sendo aceito como
-- "redirecionador do canal" — o preço é coletado, mas a oferta fica com store_id nulo
-- (sem limite de Pix por loja e sem o nome da loja no alerta).
--
-- ┌─ ANTES DE RODAR ────────────────────────────────────────────────────────────────────────────┐
-- │ 1) select id, domains from stores order by id;                                              │
-- │    Se os seus ids não forem os de baixo (ex.: "mercado_livre" em vez de "mercadolivre"),    │
-- │    troque os ids no INSERT para os seus. Dois ids "donos" do mesmo domínio bagunçam a       │
-- │    detecção de loja (o `store_for_host` fica com o domínio mais específico).                │
-- │ 2) Rode de preferência em modo learning/paused — o seed não gera oferta nenhuma; só         │
-- │    amplia o reconhecimento de loja.                                                         │
-- │ 3) Se a tabela `stores` tiver colunas NOT NULL sem default (ex.: `name`), acrescente-as      │
-- │    no INSERT e no SELECT final. Colunas que o app lê: id, domains, pix_enabled,             │
-- │    max_unpaid_pix_per_hour, max_unpaid_pix_per_day, is_active.                              │
-- └────────────────────────────────────────────────────────────────────────────────────────────┘
--
-- Idempotente (pode rodar 2x). `on conflict`: atualiza apenas a lista de domínios;
-- `pix_enabled`/`is_active` da loja que já existe são PRESERVADOS de propósito.

insert into stores (id, domains, pix_enabled, is_active) values
  -- marketplaces
  ('amazon',       array['amazon.com.br', 'amazon.com', 'amzn.to', 'amzn.com', 'a.co'], false, true),
  ('mercadolivre', array['mercadolivre.com.br', 'mercadolivre.com', 'meli.la'],         false, true),
  ('shopee',       array['shopee.com.br', 'shopee.com', 'shope.ee', 'shp.ee', 's.shopee.com.br'], false, true),
  ('aliexpress',   array['aliexpress.com', 'pt.aliexpress.com', 'm.aliexpress.com', 'aliexpress.us'], false, true),
  ('magalu',       array['magazineluiza.com.br', 'magalu.com'],                         false, true),

  -- grandes magazines / varejo
  ('americanas',   array['americanas.com.br', 'americanas.com'],                        false, true),
  ('submarino',    array['submarino.com.br'],                                           false, true),
  ('casasbahia',   array['casasbahia.com.br', 'casasbahia.com'],                        false, true),
  ('extra',        array['extra.com.br', 'extra.com'],                                  false, true),
  ('pontofrio',    array['pontofrio.com.br', 'pontofrio.com'],                          false, true),
  ('carrefour',    array['carrefour.com.br'],                                           false, true),
  ('fastshop',     array['fastshop.com.br'],                                            false, true),

  -- hardware / games / periféricos
  ('kabum',        array['kabum.com.br', 'kabum.com'],                                  false, true),
  ('terabyteshop', array['terabyteshop.com.br', 'terabyteshop.com'],                    false, true),
  ('pichau',       array['pichau.com.br', 'pichau.com'],                                false, true),
  ('girafa',       array['girafa.com.br'],                                              false, true),

  -- marcas (o link de oferta dessas lojas também é link de loja)
  ('dell',         array['dell.com'],                                                   false, true),
  ('lenovo',       array['lenovo.com'],                                                 false, true),
  ('samsung',      array['samsung.com'],                                                false, true),
  ('lg',           array['lg.com'],                                                     false, true),
  ('apple',        array['apple.com'],                                                  false, true),

  -- moda / esporte
  ('netshoes',     array['netshoes.com.br'],                                            false, true),
  ('centauro',     array['centauro.com.br'],                                            false, true),
  ('nike',         array['nike.com.br'],                                                false, true),
  ('adidas',       array['adidas.com.br'],                                              false, true),
  ('dafiti',       array['dafiti.com.br'],                                              false, true),
  ('renner',       array['lojasrenner.com.br'],                                         false, true),
  ('riachuelo',    array['riachuelo.com.br'],                                           false, true),

  -- casa / pet / construção
  ('madeiramadeira', array['madeiramadeira.com.br'],                                    false, true),
  ('mobly',        array['mobly.com.br'],                                               false, true),
  ('tokstok',      array['tokstok.com.br'],                                             false, true),
  ('leroymerlin',  array['leroymerlin.com.br'],                                         false, true),
  ('havan',        array['havan.com.br'],                                               false, true),
  ('petz',         array['petz.com.br'],                                                false, true),
  ('cobasi',       array['cobasi.com.br'],                                              false, true),

  -- beleza / saúde
  ('drogasil',     array['drogasil.com.br'],                                            false, true),
  ('drogariasaopaulo', array['drogariasaopaulo.com.br'],                                false, true),
  ('pacheco',      array['drogariapacheco.com.br'],                                     false, true),
  ('epocacosmeticos', array['epocacosmeticos.com.br'],                                  false, true),
  ('boticario',    array['boticario.com.br'],                                           false, true),
  ('natura',       array['natura.com.br'],                                              false, true),
  ('sephora',      array['sephora.com.br'],                                             false, true)
on conflict (id) do update
   set domains = excluded.domains
 where stores.domains is distinct from excluded.domains;

-- Conferência: quantas lojas ativas e com quais domínios
select id, domains, pix_enabled, is_active
  from stores
 where is_active
 order by id;
