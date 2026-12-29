"""DDL aditivo e idempotente para Costeo, lotes e inventario valorizado."""


def costing_schema_migrations() -> list[str]:
    return [
        """
        CREATE TABLE IF NOT EXISTS costeo_operaciones (
            id TEXT PRIMARY KEY,
            proveedor TEXT,
            referencia TEXT,
            estado TEXT NOT NULL DEFAULT 'BORRADOR'
                CHECK (estado IN ('BORRADOR','ESTIMADO','DEFINITIVO','RECTIFICADO')),
            moneda_compra TEXT NOT NULL DEFAULT 'USD',
            pi_referencias JSONB NOT NULL DEFAULT '[]'::jsonb,
            invoice_referencias JSONB NOT NULL DEFAULT '[]'::jsonb,
            pl_referencias JSONB NOT NULL DEFAULT '[]'::jsonb,
            embarque_referencias JSONB NOT NULL DEFAULT '[]'::jsonb,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            version_actual INTEGER NOT NULL DEFAULT 0,
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_operaciones_estado ON costeo_operaciones(estado, actualizado_en DESC)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_costeo_operaciones_batch_key ON costeo_operaciones ((metadata->>'batch_key')) WHERE metadata ? 'batch_key'",
        """
        CREATE TABLE IF NOT EXISTS costeo_documentos (
            id TEXT PRIMARY KEY,
            operacion_id TEXT REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            tipo TEXT NOT NULL,
            nombre_original TEXT NOT NULL,
            ruta_almacenamiento TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            mime_type TEXT,
            tamano_bytes BIGINT NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            cargado_por TEXT,
            cargado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (operacion_id, tipo, sha256)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_documentos_operacion ON costeo_documentos(operacion_id, cargado_en)",
        """
        CREATE TABLE IF NOT EXISTS costeo_lineas (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            documento_id TEXT REFERENCES costeo_documentos(id),
            tipo_fuente TEXT NOT NULL,
            hoja TEXT,
            fila_origen INTEGER,
            bloque_id TEXT,
            bloque_tipo TEXT,
            sku TEXT,
            codigo_femaco TEXT,
            descripcion_en TEXT,
            descripcion_es TEXT,
            cantidad NUMERIC(24,8) NOT NULL DEFAULT 0,
            unidad TEXT,
            cajas NUMERIC(24,8) NOT NULL DEFAULT 0,
            peso_bruto NUMERIC(24,8) NOT NULL DEFAULT 0,
            peso_neto NUMERIC(24,8) NOT NULL DEFAULT 0,
            volumen_caja NUMERIC(24,10) NOT NULL DEFAULT 0,
            volumen_total NUMERIC(24,10) NOT NULL DEFAULT 0,
            contenedor TEXT,
            sello TEXT,
            precio_unitario NUMERIC(24,10) NOT NULL DEFAULT 0,
            valor_total NUMERIC(24,8) NOT NULL DEFAULT 0,
            moneda TEXT DEFAULT 'USD',
            datos_originales JSONB NOT NULL DEFAULT '{}'::jsonb,
            datos_corregidos JSONB NOT NULL DEFAULT '{}'::jsonb,
            activa BOOLEAN NOT NULL DEFAULT TRUE,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_lineas_op_fuente ON costeo_lineas(operacion_id, tipo_fuente)",
        "CREATE INDEX IF NOT EXISTS idx_costeo_lineas_sku ON costeo_lineas(sku)",
        "CREATE INDEX IF NOT EXISTS idx_costeo_lineas_contenedor ON costeo_lineas(operacion_id, contenedor)",
        # Los vacíos documentales deben conservarse como NULL para que la
        # revisión los distinga de un cero real. No se modifica ningún borrador.
        "ALTER TABLE costeo_lineas ALTER COLUMN cantidad DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN cantidad DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN cajas DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN cajas DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN peso_bruto DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN peso_bruto DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN peso_neto DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN peso_neto DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN volumen_caja DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN volumen_caja DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN volumen_total DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN volumen_total DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN precio_unitario DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN precio_unitario DROP DEFAULT",
        "ALTER TABLE costeo_lineas ALTER COLUMN valor_total DROP NOT NULL",
        "ALTER TABLE costeo_lineas ALTER COLUMN valor_total DROP DEFAULT",
        """
        CREATE TABLE IF NOT EXISTS costeo_discrepancias (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            sku TEXT,
            tipo TEXT NOT NULL,
            detalle JSONB NOT NULL DEFAULT '{}'::jsonb,
            bloqueante BOOLEAN NOT NULL DEFAULT TRUE,
            resuelta BOOLEAN NOT NULL DEFAULT FALSE,
            resolucion TEXT,
            resuelta_por TEXT,
            resuelta_en TIMESTAMPTZ,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_discrepancias_op ON costeo_discrepancias(operacion_id, resuelta, bloqueante)",
        """
        CREATE TABLE IF NOT EXISTS costeo_correcciones (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            linea_id TEXT REFERENCES costeo_lineas(id),
            campo TEXT NOT NULL,
            valor_original JSONB,
            valor_corregido JSONB,
            motivo TEXT NOT NULL,
            usuario TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_pagos (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            fecha DATE,
            monto_usd NUMERIC(24,8) NOT NULL DEFAULT 0,
            porcentaje NUMERIC(12,8),
            tipo_cambio NUMERIC(20,8),
            monto_clp NUMERIC(24,8),
            es_estimacion BOOLEAN NOT NULL DEFAULT FALSE,
            observaciones TEXT,
            documento_id TEXT REFERENCES costeo_documentos(id),
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_pagos_operacion ON costeo_pagos(operacion_id, fecha)",
        """
        CREATE TABLE IF NOT EXISTS costeo_pago_asignaciones (
            id TEXT PRIMARY KEY,
            pago_id TEXT NOT NULL REFERENCES costeo_pagos(id) ON DELETE CASCADE,
            packing_list_ref TEXT NOT NULL,
            monto_usd NUMERIC(24,8) NOT NULL,
            UNIQUE (pago_id, packing_list_ref)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_gasto_catalogo (
            id TEXT PRIMARY KEY,
            nombre TEXT NOT NULL,
            categoria TEXT,
            activo BOOLEAN NOT NULL DEFAULT TRUE,
            configuracion JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_costeo_gasto_catalogo_nombre ON costeo_gasto_catalogo(LOWER(nombre)) WHERE activo=TRUE",
        """
        CREATE TABLE IF NOT EXISTS costeo_gasto_plantillas (
            id TEXT PRIMARY KEY,
            nombre TEXT NOT NULL UNIQUE,
            descripcion TEXT,
            items JSONB NOT NULL DEFAULT '[]'::jsonb,
            activo BOOLEAN NOT NULL DEFAULT TRUE,
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_gastos (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id) ON DELETE CASCADE,
            catalogo_id TEXT REFERENCES costeo_gasto_catalogo(id),
            nombre TEXT NOT NULL,
            categoria TEXT,
            monto NUMERIC(24,8) NOT NULL DEFAULT 0,
            porcentaje NUMERIC(12,8) NOT NULL DEFAULT 0,
            base_porcentaje NUMERIC(24,8) NOT NULL DEFAULT 0,
            base_descripcion TEXT,
            moneda TEXT NOT NULL DEFAULT 'CLP',
            tipo_cambio NUMERIC(20,8),
            alcance JSONB NOT NULL DEFAULT '{}'::jsonb,
            incorporable BOOLEAN NOT NULL DEFAULT TRUE,
            observaciones TEXT,
            documento_id TEXT REFERENCES costeo_documentos(id),
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_gastos_operacion ON costeo_gastos(operacion_id)",
        """
        CREATE TABLE IF NOT EXISTS costeo_versiones (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id),
            numero INTEGER NOT NULL,
            estado TEXT NOT NULL,
            snapshot JSONB NOT NULL,
            motivo TEXT,
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (operacion_id, numero)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_resultados (
            id TEXT PRIMARY KEY,
            version_id TEXT NOT NULL REFERENCES costeo_versiones(id) ON DELETE CASCADE,
            sku TEXT NOT NULL,
            codigo_femaco TEXT,
            cantidad NUMERIC(24,8) NOT NULL,
            cajas NUMERIC(24,8) NOT NULL DEFAULT 0,
            volumen_total NUMERIC(24,10) NOT NULL,
            participacion_volumen NUMERIC(24,12) NOT NULL,
            costo_base_total_clp NUMERIC(24,8) NOT NULL,
            gastos_total_clp NUMERIC(24,8) NOT NULL,
            costo_total_clp NUMERIC(24,8) NOT NULL,
            costo_unitario_clp NUMERIC(24,10) NOT NULL,
            desglose_gastos JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (version_id, sku)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_resultados_sku ON costeo_resultados(sku, creado_en DESC)",
        """
        CREATE TABLE IF NOT EXISTS costeo_recepciones (
            id TEXT PRIMARY KEY,
            operacion_id TEXT NOT NULL REFERENCES costeo_operaciones(id),
            version_id TEXT NOT NULL REFERENCES costeo_versiones(id),
            fecha_recepcion DATE NOT NULL,
            packing_list_ref TEXT,
            pi_ref TEXT,
            contenedor TEXT,
            referencia_externa TEXT,
            estado TEXT NOT NULL DEFAULT 'CONFIRMADA',
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (operacion_id, referencia_externa)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_recepcion_detalle (
            id TEXT PRIMARY KEY,
            recepcion_id TEXT NOT NULL REFERENCES costeo_recepciones(id) ON DELETE CASCADE,
            sku TEXT NOT NULL,
            codigo_femaco TEXT,
            cantidad NUMERIC(24,8) NOT NULL CHECK (cantidad > 0),
            costo_unitario_clp NUMERIC(24,10) NOT NULL,
            UNIQUE (recepcion_id, sku)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS inventario_lotes_valorizados (
            id TEXT PRIMARY KEY,
            sku TEXT NOT NULL,
            codigo_femaco TEXT,
            tipo_origen TEXT NOT NULL,
            origen_id TEXT,
            operacion_id TEXT REFERENCES costeo_operaciones(id),
            version_id TEXT REFERENCES costeo_versiones(id),
            packing_list_ref TEXT,
            invoice_ref TEXT,
            pi_ref TEXT,
            contenedor TEXT,
            fecha_recepcion DATE NOT NULL,
            cantidad_original NUMERIC(24,8) NOT NULL CHECK (cantidad_original >= 0),
            cantidad_consumida NUMERIC(24,8) NOT NULL DEFAULT 0 CHECK (cantidad_consumida >= 0),
            cantidad_remanente NUMERIC(24,8) NOT NULL CHECK (cantidad_remanente >= 0),
            costo_unitario_clp NUMERIC(24,10) NOT NULL CHECK (costo_unitario_clp >= 0),
            valor_inicial_clp NUMERIC(24,8) NOT NULL,
            valor_remanente_clp NUMERIC(24,8) NOT NULL,
            estado TEXT NOT NULL DEFAULT 'ACTIVO',
            es_estimado BOOLEAN NOT NULL DEFAULT FALSE,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_lotes_fifo ON inventario_lotes_valorizados(sku, fecha_recepcion, id) WHERE cantidad_remanente > 0",
        """
        CREATE TABLE IF NOT EXISTS inventario_lote_movimientos (
            id TEXT PRIMARY KEY,
            lote_id TEXT REFERENCES inventario_lotes_valorizados(id),
            sku TEXT NOT NULL,
            tipo TEXT NOT NULL,
            cantidad NUMERIC(24,8) NOT NULL,
            costo_unitario_clp NUMERIC(24,10),
            costo_total_clp NUMERIC(24,8),
            referencia_tipo TEXT,
            referencia_id TEXT,
            idempotency_key TEXT NOT NULL UNIQUE,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_por TEXT,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_lote_movimientos_sku ON inventario_lote_movimientos(sku, creado_en)",
        """
        CREATE TABLE IF NOT EXISTS inventario_snapshots (
            id TEXT PRIMARY KEY,
            fecha_efectiva DATE NOT NULL,
            procesado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            fuente TEXT NOT NULL,
            nombre_archivo TEXT,
            sha256 TEXT NOT NULL,
            es_parcial BOOLEAN NOT NULL DEFAULT FALSE,
            ambito TEXT NOT NULL DEFAULT 'FEMACO',
            estado TEXT NOT NULL DEFAULT 'VALIDO',
            creado_por TEXT,
            UNIQUE (sha256, ambito)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS inventario_snapshot_detalle (
            id TEXT PRIMARY KEY,
            snapshot_id TEXT NOT NULL REFERENCES inventario_snapshots(id) ON DELETE CASCADE,
            sku TEXT NOT NULL,
            codigo_femaco TEXT,
            ubicacion TEXT NOT NULL DEFAULT '',
            cantidad NUMERIC(24,8) NOT NULL,
            UNIQUE (snapshot_id, sku, ubicacion)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_snapshot_detalle_sku ON inventario_snapshot_detalle(sku, snapshot_id)",
        """
        CREATE TABLE IF NOT EXISTS inventario_conciliaciones (
            id TEXT PRIMARY KEY,
            snapshot_anterior_id TEXT REFERENCES inventario_snapshots(id),
            snapshot_actual_id TEXT NOT NULL REFERENCES inventario_snapshots(id),
            sku TEXT NOT NULL,
            ubicacion TEXT NOT NULL DEFAULT '',
            stock_anterior NUMERIC(24,8) NOT NULL DEFAULT 0,
            stock_actual NUMERIC(24,8) NOT NULL DEFAULT 0,
            movimientos_netos_conocidos NUMERIC(24,8) NOT NULL DEFAULT 0,
            diferencia_residual NUMERIC(24,8) NOT NULL DEFAULT 0,
            estado TEXT NOT NULL DEFAULT 'PENDIENTE',
            movimiento_id TEXT REFERENCES inventario_lote_movimientos(id),
            detalle JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (snapshot_actual_id, sku, ubicacion)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_transformaciones_maquila (
            id TEXT PRIMARY KEY,
            liquidacion_id INTEGER NOT NULL UNIQUE,
            estado TEXT NOT NULL,
            costo_origen_clp NUMERIC(24,8) NOT NULL DEFAULT 0,
            costo_materiales_clp NUMERIC(24,8) NOT NULL DEFAULT 0,
            costo_adicional_clp NUMERIC(24,8) NOT NULL DEFAULT 0,
            detalle JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS costeo_auditoria (
            id TEXT PRIMARY KEY,
            entidad TEXT NOT NULL,
            entidad_id TEXT NOT NULL,
            accion TEXT NOT NULL,
            usuario TEXT,
            detalle JSONB NOT NULL DEFAULT '{}'::jsonb,
            creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_costeo_auditoria_entidad ON costeo_auditoria(entidad, entidad_id, creado_en DESC)",
        "ALTER TABLE usuarios ADD COLUMN IF NOT EXISTS costeo_habilitado BOOLEAN DEFAULT FALSE",
        "ALTER TABLE costeo_pagos ADD COLUMN IF NOT EXISTS tipo_cambio_base NUMERIC(24,8)",
        "ALTER TABLE costeo_pagos ADD COLUMN IF NOT EXISTS factor_margen NUMERIC(12,8)",
        """
        INSERT INTO costeo_gasto_catalogo(id,nombre,categoria,configuracion,creado_por)
        VALUES
          ('catalog_flete_internacional','Flete internacional','Logística',jsonb_build_object('mode','fixed','monto',9000,'moneda','USD','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','observaciones','Referencia provisional: USD 9.000 por embarque. Confirmar contra la factura o respaldo del proveedor.'),'SYSTEM'),
          ('catalog_seguro_internacional','Seguro internacional','Seguros',jsonb_build_object('mode','fixed','monto',2400,'moneda','USD','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','observaciones','Referencia provisional: USD 2.400 por embarque. Confirmar si corresponde a seguro o a una diferencia de flete.'),'SYSTEM'),
          ('catalog_recargo_importacion','Recargo de importación','Importación',jsonb_build_object('mode','percentage','porcentaje',1,'moneda','USD','incorporable',true,'scope_type','operation','base_descripcion','Costo importado: FOB + flete + seguro','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','observaciones','Referencia provisional del costeo antiguo. Confirmar qué cubre antes de utilizarlo.'),'SYSTEM'),
          ('catalog_seguro_carga','Seguro de carga','Seguros',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','Utilizar solamente cuando exista póliza o factura separada y verificar que no esté incluido en Seguro internacional.'),'SYSTEM'),
          ('catalog_agencia_aduanas','Agencia de aduanas','Aduana',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','referencia_acumulada_clp',3524143,'periodo_referencia','Enero a noviembre de 2026','observaciones','El total acumulado contable es solo referencia. Ingresar únicamente la factura asociada al embarque.'),'SYSTEM'),
          ('catalog_despacho','Gastos de despacho','Aduana',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR'),'SYSTEM'),
          ('catalog_derechos','Derechos aduaneros / arancel','Aduana',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','Confirmar si existe arancel o exención y adjuntar el documento de aduana.'),'SYSTEM'),
          ('catalog_almacenamiento','Almacenamiento','Logística',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','container','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','Puede aplicarse a contenedores específicos; ingresar solamente montos respaldados.'),'SYSTEM'),
          ('catalog_manipulacion','Manipulación','Logística',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','container','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM'),
          ('catalog_portuarios','Gastos portuarios y transporte puerto-bodega','Logística',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','referencia_acumulada_clp',13145531,'periodo_referencia','Enero a noviembre de 2026','observaciones','El total acumulado contable es solo referencia. Ingresar facturas de transporte, navieras y terminales del embarque.'),'SYSTEM'),
          ('catalog_seguimiento_carga','Seguimiento de carga','Logística',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','estado_referencia','PENDIENTE','observaciones','Concepto observado como Seguir Carga en el Invoice. Confirmar su respaldo antes de cerrar el costeo.'),'SYSTEM'),
          ('catalog_documentacion','Documentación','Administración',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM'),
          ('catalog_desaduanamiento','Desaduanamiento','Aduana',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM'),
          ('catalog_flete_nacional','Flete nacional','Logística',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM'),
          ('catalog_embalaje','Embalaje','Producción',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','sku','distribucion','VOLUMEN','estado_referencia','PENDIENTE','referencia_acumulada_clp',28361540,'periodo_referencia','Enero a noviembre de 2026','observaciones','El total contable no se aplica automáticamente. Identificar embalajes directamente relacionados con el SKU o la maquila.'),'SYSTEM'),
          ('catalog_insumos_maquila','Insumos y costos de maquila','Producción',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','sku','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','Aplicar únicamente a ejecuciones confirmadas de maquila y con distribución aprobada.'),'SYSTEM'),
          ('catalog_mermas','Mermas o pérdidas','Operación',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',false,'scope_type','sku','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','No incorporar automáticamente; requiere cantidad, motivo y autorización.'),'SYSTEM'),
          ('catalog_comisiones','Comisiones','Financiero',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',false,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM'),
          ('catalog_bancarios','Gastos bancarios / transferencias','Financiero',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',false,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','POR_CONFIRMAR','referencia_acumulada_clp',891159,'periodo_referencia','Enero a noviembre de 2026','observaciones','El total acumulado contable es solo referencia. Ingresar únicamente cargos asociados al pago exterior de la operación.'),'SYSTEM'),
          ('catalog_financiamiento','Intereses y costos financieros','Financiero',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',false,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE','observaciones','Registrar cuando se identifique el financiamiento utilizado y su relación con la importación.'),'SYSTEM'),
          ('catalog_otros','Otros gastos','Otros',jsonb_build_object('mode','fixed','moneda','CLP','incorporable',true,'scope_type','operation','distribucion','VOLUMEN','estado_referencia','PENDIENTE'),'SYSTEM')
        ON CONFLICT (id) DO UPDATE
        SET configuracion=EXCLUDED.configuracion, actualizado_en=NOW()
        WHERE costeo_gasto_catalogo.configuracion='{}'::jsonb
        """,
        """
        INSERT INTO costeo_gasto_plantillas(id,nombre,descripcion,items,activo,creado_por)
        VALUES (
          'expense_template_femaco_importacion_provisional',
          'Importación FEMACO provisional',
          'Conceptos levantados en diciembre de 2026. Todos son editables y deben confirmarse para cada embarque.',
          '[
            {"catalogo_id":"catalog_flete_internacional"},
            {"catalogo_id":"catalog_seguro_internacional"},
            {"catalogo_id":"catalog_recargo_importacion"},
            {"catalogo_id":"catalog_agencia_aduanas"},
            {"catalogo_id":"catalog_derechos"},
            {"catalogo_id":"catalog_portuarios"},
            {"catalogo_id":"catalog_almacenamiento"},
            {"catalogo_id":"catalog_manipulacion"},
            {"catalogo_id":"catalog_flete_nacional"},
            {"catalogo_id":"catalog_bancarios"},
            {"catalogo_id":"catalog_financiamiento"}
          ]'::jsonb,
          TRUE,
          'SYSTEM'
        )
        ON CONFLICT (nombre) DO NOTHING
        """,
        """
        INSERT INTO costeo_gasto_plantillas(id,nombre,descripcion,items,activo,creado_por)
        VALUES (
          'expense_template_femaco_real',
          'Costeo FEMACO real',
          'Propone los gastos detectados en el PL y el Invoice. El dólar de costeo usa el dólar base por 1,05; los importes se revisan por operación.',
          '[
            {"catalogo_id":"catalog_seguro_internacional"},
            {"catalogo_id":"catalog_flete_internacional"},
            {"catalogo_id":"catalog_flete_nacional"},
            {"catalogo_id":"catalog_seguro_carga"},
            {"catalogo_id":"catalog_agencia_aduanas"},
            {"catalogo_id":"catalog_despacho"},
            {"catalogo_id":"catalog_almacenamiento"},
            {"catalogo_id":"catalog_otros"},
            {"catalogo_id":"catalog_seguimiento_carga"}
          ]'::jsonb,
          TRUE,
          'SYSTEM'
        )
        ON CONFLICT (nombre) DO NOTHING
        """,
    ]

