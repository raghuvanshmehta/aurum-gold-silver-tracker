(function () {
    'use strict';

    function createStudioEnvMap(THREE, renderer) {
        try {
            const pmrem = new THREE.PMREMGenerator(renderer);
            pmrem.compileEquirectangularShader();

            const envScene = new THREE.Scene();
            envScene.background = new THREE.Color(0x060709);

            // Soft studio light-box panels for realistic metallic reflections
            const panelGeo = new THREE.PlaneGeometry(1, 1);
            const panels = [
                { pos: [0, 5, 3], rot: [Math.PI / 2.6, 0, 0], scale: [10, 6, 1], color: 0xfff4dc, intensity: 3.2 },
                { pos: [-6, 1.5, 2], rot: [0, Math.PI / 2.2, 0], scale: [8, 8, 1], color: 0xe6eaf0, intensity: 1.8 },
                { pos: [6, 0.5, 2.5], rot: [0, -Math.PI / 2.3, 0], scale: [7, 7, 1], color: 0xffdf9e, intensity: 2.2 },
                { pos: [0, -5, 1], rot: [-Math.PI / 2, 0, 0], scale: [9, 6, 1], color: 0x4a3b20, intensity: 1.1 }
            ];

            panels.forEach(function (p) {
                const mat = new THREE.MeshBasicMaterial({
                    color: new THREE.Color(p.color).multiplyScalar(p.intensity),
                    side: THREE.DoubleSide
                });
                const mesh = new THREE.Mesh(panelGeo, mat);
                mesh.position.set(p.pos[0], p.pos[1], p.pos[2]);
                mesh.rotation.set(p.rot[0], p.rot[1], p.rot[2]);
                mesh.scale.set(p.scale[0], p.scale[1], p.scale[2]);
                envScene.add(mesh);
            });

            const envRT = pmrem.fromScene(envScene, 0.04);
            pmrem.dispose();
            return envRT.texture;
        } catch (e) {
            return null;
        }
    }

    function createRoundedRectShape(THREE, width, height, radius) {
        const shape = new THREE.Shape();
        const x = -width / 2;
        const y = -height / 2;
        shape.moveTo(x + radius, y);
        shape.lineTo(x + width - radius, y);
        shape.quadraticCurveTo(x + width, y, x + width, y + radius);
        shape.lineTo(x + width, y + height - radius);
        shape.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
        shape.lineTo(x + radius, y + height);
        shape.quadraticCurveTo(x, y + height, x, y + height - radius);
        shape.lineTo(x, y + radius);
        shape.quadraticCurveTo(x, y, x + radius, y);
        return shape;
    }

    function createBrushedEngravedTextures(THREE, opts) {
        const size = opts.size || 512;
        const colorCanvas = document.createElement('canvas');
        const bumpCanvas = document.createElement('canvas');
        colorCanvas.width = bumpCanvas.width = size;
        colorCanvas.height = bumpCanvas.height = size;

        const cCtx = colorCanvas.getContext('2d');
        const bCtx = bumpCanvas.getContext('2d');

        // Base metallic surface + fine brushed grain
        cCtx.fillStyle = opts.baseColor;
        cCtx.fillRect(0, 0, size, size);

        bCtx.fillStyle = '#808080';
        bCtx.fillRect(0, 0, size, size);

        for (let i = 0; i < size; i += 2) {
            const alpha = 0.015 + ((i * 17) % 11) * 0.0025;
            cCtx.fillStyle = i % 4 === 0 ? `rgba(255,255,255,${alpha})` : `rgba(0,0,0,${alpha})`;
            cCtx.fillRect(0, i, size, 1);
            bCtx.fillStyle = i % 4 === 0 ? 'rgba(145,145,145,0.22)' : 'rgba(110,110,110,0.22)';
            bCtx.fillRect(0, i, size, 1);
        }

        // Subtle stamped border
        const pad = size * 0.1;
        cCtx.strokeStyle = opts.engraveColor;
        cCtx.lineWidth = size * 0.012;
        cCtx.strokeRect(pad, pad, size - pad * 2, size - pad * 2);

        bCtx.strokeStyle = '#383838';
        bCtx.lineWidth = size * 0.014;
        bCtx.strokeRect(pad, pad, size - pad * 2, size - pad * 2);

        // Engraved typography
        cCtx.fillStyle = opts.engraveColor;
        cCtx.textAlign = 'center';
        cCtx.textBaseline = 'middle';

        bCtx.fillStyle = '#242424';
        bCtx.textAlign = 'center';
        bCtx.textBaseline = 'middle';

        if (opts.eyebrow) {
            cCtx.font = `600 ${Math.round(size * 0.055)}px "Plus Jakarta Sans", -apple-system, sans-serif`;
            bCtx.font = cCtx.font;
            cCtx.fillText(opts.eyebrow, size / 2, size * 0.30);
            bCtx.fillText(opts.eyebrow, size / 2, size * 0.30);
        }

        cCtx.font = `700 ${Math.round(size * opts.titleScale)}px "Plus Jakarta Sans", -apple-system, sans-serif`;
        bCtx.font = cCtx.font;
        cCtx.fillText(opts.title, size / 2, size * 0.48);
        bCtx.fillText(opts.title, size / 2, size * 0.48);

        if (opts.subtitle) {
            cCtx.font = `600 ${Math.round(size * opts.subScale)}px "Plus Jakarta Sans", -apple-system, sans-serif`;
            bCtx.font = cCtx.font;
            cCtx.fillText(opts.subtitle, size / 2, size * 0.65);
            bCtx.fillText(opts.subtitle, size / 2, size * 0.65);
        }

        const map = new THREE.CanvasTexture(colorCanvas);
        const bumpMap = new THREE.CanvasTexture(bumpCanvas);
        map.anisotropy = 4;
        bumpMap.anisotropy = 4;
        return { map: map, bumpMap: bumpMap };
    }

    function initAurumHero3D() {
        const stage = document.getElementById('aurumHeroStage');
        const canvas = document.getElementById('aurumHeroCanvas');
        const fallback = document.getElementById('aurumHeroFallback');
        if (!stage || !canvas) return;

        // Graceful fallback if Three.js CDN failed
        if (typeof window.THREE === 'undefined') return;

        const reducedMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        const isMobile = window.innerWidth < 768;

        let renderer;
        try {
            renderer = new THREE.WebGLRenderer({
                canvas: canvas,
                alpha: true,
                antialias: !isMobile,
                powerPreference: isMobile ? 'low-power' : 'high-performance'
            });
        } catch (err) {
            return;
        }

        const THREE = window.THREE;
        const scene = new THREE.Scene();

        const width = stage.clientWidth || 420;
        const height = stage.clientHeight || 420;
        const camera = new THREE.PerspectiveCamera(34, width / height, 0.1, 100);
        camera.position.set(0, 0.25, 6.4);

        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, isMobile ? 1.5 : 2));
        renderer.setSize(width, height, false);
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.12;

        const envMap = createStudioEnvMap(THREE, renderer);
        if (envMap) {
            scene.environment = envMap;
        }

        // Controlled studio lighting
        const ambient = new THREE.AmbientLight(0xfff6e5, 0.45);
        scene.add(ambient);

        const keyLight = new THREE.DirectionalLight(0xffe8ba, 2.4);
        keyLight.position.set(4.5, 6.0, 5.5);
        scene.add(keyLight);

        const rimLight = new THREE.DirectionalLight(0xd2d7df, 1.7);
        rimLight.position.set(-5.0, 2.5, -3.5);
        scene.add(rimLight);

        const fillLight = new THREE.PointLight(0xd6b46a, 1.1, 14);
        fillLight.position.set(1.2, -3.2, 3.2);
        scene.add(fillLight);

        const root = new THREE.Group();
        root.scale.setScalar(reducedMotion ? 1 : 0.9);
        scene.add(root);

        // --- MAIN OBJECT: Champagne-Gold Bullion Bar ---
        const barGroup = new THREE.Group();
        barGroup.position.set(-0.22, 0.08, 0);
        barGroup.rotation.set(0.16, -0.34, -0.06);

        const barW = 1.52;
        const barH = 2.48;
        const barDepth = 0.42;
        const bevel = 0.085;

        const barShape = createRoundedRectShape(THREE, barW, barH, 0.14);
        const barGeo = new THREE.ExtrudeGeometry(barShape, {
            depth: barDepth,
            bevelEnabled: true,
            bevelThickness: bevel,
            bevelSize: bevel,
            bevelSegments: isMobile ? 4 : 7,
            curveSegments: isMobile ? 10 : 16
        });
        barGeo.center();

        const goldMat = new THREE.MeshStandardMaterial({
            color: 0xd6b46a,
            metalness: 0.94,
            roughness: 0.2,
            envMapIntensity: 1.25
        });

        const barMesh = new THREE.Mesh(barGeo, goldMat);
        barGroup.add(barMesh);

        // Engraved AU 999.9 front & back faces
        const goldTex = createBrushedEngravedTextures(THREE, {
            size: isMobile ? 256 : 512,
            baseColor: '#D6B46A',
            engraveColor: '#7B5E22',
            eyebrow: 'AURUM',
            title: 'AU',
            titleScale: 0.22,
            subtitle: '999.9',
            subScale: 0.125
        });

        const faceMat = new THREE.MeshStandardMaterial({
            map: goldTex.map,
            bumpMap: goldTex.bumpMap,
            bumpScale: 0.018,
            metalness: 0.92,
            roughness: 0.22,
            envMapIntensity: 1.15
        });

        const faceGeo = new THREE.PlaneGeometry(barW * 0.86, barH * 0.88);
        const frontFace = new THREE.Mesh(faceGeo, faceMat);
        frontFace.position.z = barDepth / 2 + bevel + 0.002;
        barGroup.add(frontFace);

        const backFace = new THREE.Mesh(faceGeo, faceMat);
        backFace.position.z = -(barDepth / 2 + bevel + 0.002);
        backFace.rotation.y = Math.PI;
        barGroup.add(backFace);

        root.add(barGroup);

        // --- SECONDARY OBJECT: Polished Silver Bullion Coin ---
        const coinGroup = new THREE.Group();
        coinGroup.position.set(1.12, -0.78, 0.62);
        coinGroup.rotation.set(0.24, -0.45, 0.12);

        const coinRadius = 0.54;
        const coinThickness = 0.085;
        const coinSegs = isMobile ? 40 : 64;

        const silverMat = new THREE.MeshStandardMaterial({
            color: 0xc5cad1,
            metalness: 0.96,
            roughness: 0.14,
            envMapIntensity: 1.35
        });

        const coinBodyGeo = new THREE.CylinderGeometry(coinRadius, coinRadius, coinThickness, coinSegs);
        coinBodyGeo.rotateX(Math.PI / 2);
        const coinBody = new THREE.Mesh(coinBodyGeo, silverMat);
        coinGroup.add(coinBody);

        const rimGeo = new THREE.TorusGeometry(coinRadius - 0.018, 0.02, 12, coinSegs);
        const frontRim = new THREE.Mesh(rimGeo, silverMat);
        frontRim.position.z = coinThickness / 2;
        coinGroup.add(frontRim);

        const backRim = new THREE.Mesh(rimGeo, silverMat);
        backRim.position.z = -coinThickness / 2;
        coinGroup.add(backRim);

        const silverTex = createBrushedEngravedTextures(THREE, {
            size: isMobile ? 256 : 512,
            baseColor: '#C5CAD1',
            engraveColor: '#5B616B',
            eyebrow: 'FINE SILVER',
            title: 'AG',
            titleScale: 0.22,
            subtitle: '999',
            subScale: 0.13
        });

        const coinFaceMat = new THREE.MeshStandardMaterial({
            map: silverTex.map,
            bumpMap: silverTex.bumpMap,
            bumpScale: 0.014,
            metalness: 0.94,
            roughness: 0.16,
            envMapIntensity: 1.3
        });

        const coinFaceGeo = new THREE.CircleGeometry(coinRadius - 0.025, coinSegs);
        const coinFront = new THREE.Mesh(coinFaceGeo, coinFaceMat);
        coinFront.position.z = coinThickness / 2 + 0.002;
        coinGroup.add(coinFront);

        const coinBack = new THREE.Mesh(coinFaceGeo, coinFaceMat);
        coinBack.position.z = -(coinThickness / 2 + 0.002);
        coinBack.rotation.y = Math.PI;
        coinGroup.add(coinBack);

        root.add(coinGroup);

        // Reveal WebGL canvas and hide CSS fallback once first frame renders
        renderer.render(scene, camera);
        canvas.classList.remove('opacity-0');
        if (fallback) fallback.classList.add('opacity-0', 'pointer-events-none');

        if (reducedMotion) return;

        let targetX = 0;
        let targetY = 0;
        let currentX = 0;
        let currentY = 0;
        let isVisible = true;
        let rafId = null;
        const startTime = performance.now();

        if (!isMobile) {
            window.addEventListener('pointermove', function (e) {
                const nx = (e.clientX / window.innerWidth) * 2 - 1;
                const ny = (e.clientY / window.innerHeight) * 2 - 1;
                targetX = nx * 0.14;
                targetY = -ny * 0.1;
            }, { passive: true });
        }

        function onResize() {
            const w = stage.clientWidth;
            const h = stage.clientHeight;
            if (!w || !h) return;
            camera.aspect = w / h;
            camera.updateProjectionMatrix();
            renderer.setSize(w, h, false);
        }
        window.addEventListener('resize', onResize, { passive: true });

        function animate(now) {
            if (!isVisible || document.hidden) {
                rafId = null;
                return;
            }

            const elapsed = (now - startTime) * 0.001;
            const entrance = Math.min(1, elapsed / 1.15);
            const eased = 1 - Math.pow(1 - entrance, 3);
            root.scale.setScalar(0.9 + 0.1 * eased);

            currentX += (targetX - currentX) * 0.045;
            currentY += (targetY - currentY) * 0.045;

            // Slow, dignified vertical-axis rotation + subtle float
            barGroup.rotation.y = -0.34 + elapsed * 0.14 + currentX;
            barGroup.rotation.x = 0.16 + currentY * 0.55;
            barGroup.position.y = 0.08 + Math.sin(elapsed * 0.85) * 0.055;

            // Silver coin rotates independently at a slower speed
            coinGroup.rotation.y = -0.45 + elapsed * 0.085 + currentX * 1.15;
            coinGroup.rotation.x = 0.24 + currentY * 0.7;
            coinGroup.position.y = -0.78 + Math.sin(elapsed * 0.75 + 1.2) * 0.04;

            renderer.render(scene, camera);
            rafId = requestAnimationFrame(animate);
        }

        function startLoop() {
            if (!rafId && isVisible && !document.hidden) {
                rafId = requestAnimationFrame(animate);
            }
        }

        document.addEventListener('visibilitychange', function () {
            if (document.hidden && rafId) {
                cancelAnimationFrame(rafId);
                rafId = null;
            } else {
                startLoop();
            }
        });

        if ('IntersectionObserver' in window) {
            const observer = new IntersectionObserver(function (entries) {
                isVisible = entries[0].isIntersecting;
                if (isVisible) startLoop();
            }, { threshold: 0.05 });
            observer.observe(stage);
        }

        startLoop();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAurumHero3D);
    } else {
        initAurumHero3D();
    }
})();
