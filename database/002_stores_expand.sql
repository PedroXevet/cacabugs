-- 002_stores_expand.sql — catálogo de lojas do extrator (KaBuM!, Terabyte, Pichau, AliExpress...).
--
-- Por que existe: `urls.store_for_host()` só reconhece um domínio que esteja na tabela `stores`
-- (é de lá que sai `cache.domain_map`). Domínio fora da tabela continua sendo aceito como
-- "redirecionador do canal" — o preço é coletado, mas a oferta fica com store_id nulo
-- (sem limite de Pix por loja e sem o nome da loja no alerta).
--
-- Schema observado em produção (ordem das colunas):
--   id, name (NOT NULL), domains, pix_enabled, max_unpaid_pix_per_hour,
--   max_unpaid_pix_per_day, <texto default 'unknown'>, <nullable>, is_active, <timestamp>
-- `name` é o rótulo que aparece no alerta ("em KaBuM!"). As demais colunas têm default,
-- então o INSERT abaixo só precisa de id, name, domains, pix_enabled e is_active.
--
-- ┌─ ANTES DE RODAR ────────────────────────────────────────────────────────────────────────────┐
-- │ 1) select id, name, domains from stores order by id;                                        │
-- │    Se os seus ids não forem os de baixo (ex.: "mercado_livre" em vez de "mercadolivre"),    │
-- │    troque os ids aqui. Dois ids "donos" do mesmo domínio bagunçam a detecção de loja        │
-- │    (o `store_for_host` fica com o domínio mais específico).                                 │
-- │ 2) Se a tabela tiver OUTRA coluna NOT NULL sem default, acrescente-a no INSERT.             │
-- └────────────────────────────────────────────────────────────────────────────────────────────┘
--
-- Idempotente (pode rodar 2x). `on conflict`: atualiza apenas a lista de domínios;
-- `pix_enabled`/`is_active`/`name` da loja que já existe são PRESERVADOS de propósito.

insert into stores (id, name, domains, pix_enabled, is_active) values
  -- marketplaces
  ('amazon',       'Amazon',           array['amazon.com.br', 'amazon.com', 'amzn.to', 'amzn.com', 'a.co'], false, true),
  ('mercadolivre', 'Mercado Livre',    array['mercadolivre.com.br', 'mercadolivre.com', 'meli.la'],         false, true),
  ('shopee',       'Shopee',           array['shopee.com.br', 'shopee.com', 'shope.ee', 'shp.ee', 's.shopee.com.br'], false, true),
  ('aliexpress',   'AliExpress',       array['aliexpress.com', 'pt.aliexpress.com', 'm.aliexpress.com', 'aliexpress.us'], false, true),
  ('magalu',       'Magazine Luiza',   array['magazineluiza.com.br', 'magalu.com'],                         false, true),

  -- grandes magazines / varejo
  ('americanas',   'Americanas',       array['americanas.com.br', 'americanas.com'],                        false, true),
  ('submarino',    'Submarino',        array['submarino.com.br'],                                           false, true),
  ('casasbahia',   'Casas Bahia',      array['casasbahia.com.br', 'casasbahia.com'],                        false, true),
  ('extra',        'Extra',            array['extra.com.br', 'extra.com'],                                  false, true),
  ('pontofrio',    'Ponto Frio',       array['pontofrio.com.br', 'pontofrio.com'],                          false, true),
  ('carrefour',    'Carrefour',        array['carrefour.com.br'],                                           false, true),
  ('fastshop',     'Fast Shop',        array['fastshop.com.br'],                                            false, true),

  -- hardware / games / periféricos
  ('kabum',        'KaBuM!',           array['kabum.com.br', 'kabum.com'],                                  false, true),
  ('terabyteshop', 'TerabyteShop',     array['terabyteshop.com.br', 'terabyteshop.com'],                    false, true),
  ('pichau',       'Pichau',           array['pichau.com.br', 'pichau.com'],                                false, true),
  ('girafa',       'Girafa',           array['girafa.com.br'],                                              false, true),

  -- marcas (o link de oferta dessas lojas também é link de loja)
  ('dell',         'Dell',             array['dell.com'],                                                   false, true),
  ('lenovo',       'Lenovo',           array['lenovo.com'],                                                 false, true),
  ('samsung',      'Samsung',          array['samsung.com'],                                                false, true),
  ('lg',           'LG',               array['lg.com'],                                                     false, true),
  ('apple',        'Apple',            array['apple.com'],                                                  false, true),

  -- moda / esporte
  ('netshoes',     'Netshoes',         array['netshoes.com.br'],                                            false, true),
  ('centauro',     'Centauro',         array['centauro.com.br'],                                            false, true),
  ('nike',         'Nike',             array['nike.com.br'],                                                false, true),
  ('adidas',       'Adidas',           array['adidas.com.br'],                                              false, true),
  ('dafiti',       'Dafiti',           array['dafiti.com.br'],                                              false, true),
  ('renner',       'Renner',           array['lojasrenner.com.br'],                                         false, true),
  ('riachuelo',    'Riachuelo',        array['riachuelo.com.br'],                                           false, true),

  -- casa / pet / construção
  ('madeiramadeira', 'MadeiraMadeira', array['madeiramadeira.com.br'],                                      false, true),
  ('mobly',        'Mobly',            array['mobly.com.br'],                                               false, true),
  ('tokstok',      'Tok & Stok',       array['tokstok.com.br'],                                             false, true),
  ('leroymerlin',  'Leroy Merlin',     array['leroymerlin.com.br'],                                         false, true),
  ('havan',        'Havan',            array['havan.com.br'],                                               false, true),
  ('petz',         'Petz',             array['petz.com.br'],                                                false, true),
  ('cobasi',       'Cobasi',           array['cobasi.com.br'],                                              false, true),

  -- beleza / saúde
  ('drogasil',     'Drogasil',         array['drogasil.com.br'],                                            false, true),
  ('drogariasaopaulo', 'Drogaria São Paulo', array['drogariasaopaulo.com.br'],                              false, true),
  ('pacheco',      'Drogaria Pacheco', array['drogariapacheco.com.br'],                                     false, true),
  ('epocacosmeticos', 'Época Cosméticos', array['epocacosmeticos.com.br'],                                 false, true),
  ('boticario',    'O Boticário',      array['boticario.com.br'],                                           false, true),
  ('natura',       'Natura',           array['natura.com.br'],                                              false, true),
  ('sephora',      'Sephora',          array['sephora.com.br'],                                             false, true)
on conflict (id) do update
   set domains = excluded.domains
 where stores.domains is distinct from excluded.domains;

-- Conferência: lojas ativas e seus domínios
select id, name, domains, pix_enabled, is_active
  from stores
 where is_active
 order by id;
