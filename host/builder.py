"""
image-to-CAD builder：执行模型编写的 CadQuery 零件脚本，导出单件 STEP/STL，
再合并成装配 STEP 并回传元数据
"""
import json
import os
import sys
import traceback

RESULT = 'IMAGE_CAD_BUILD_RESULT '


def emit(payload):
    print(RESULT + json.dumps(payload, ensure_ascii=False))


def main():
    if len(sys.argv) < 2:
        emit({'ok': False, 'error': 'missing request path'})
        return
    request = json.load(open(sys.argv[1], 'r', encoding='utf-8'))
    out_dir = request['outDir']
    parts = request.get('parts') or []
    os.makedirs(out_dir, exist_ok=True)
    import cadquery as cq
    from cadquery import exporters

    built = []
    shapes = []
    warnings = []
    for index, part in enumerate(parts):
        name = str(part.get('name') or ('part%d' % (index + 1))).strip() or ('part%d' % (index + 1))
        script = str(part.get('script') or '')
        if not script.strip():
            continue
        namespace = {'cq': cq, 'cadquery': cq, 'exporters': exporters, '__name__': '__image_cad__'}
        try:
            exec(compile(script, '<image-cad:%s>' % name, 'exec'), namespace, namespace)
            result = namespace.get('result') or namespace.get('part')
            if result is None:
                warnings.append(name + ': script did not assign result')
                continue
            if hasattr(result, 'toCompound'):
                shape = result.toCompound()
            elif hasattr(result, 'val'):
                shape = result.val()
            else:
                shape = result
            if shape is None:
                warnings.append(name + ': empty shape')
                continue
            step = os.path.join(out_dir, name + '.step')
            stl = os.path.join(out_dir, name + '.stl')
            exporters.export(shape, step, 'STEP')
            try:
                exporters.export(shape, stl, 'STL')
            except Exception as error:
                warnings.append(name + ': STL export failed: ' + str(error))
            built.append({'name': name, 'step': step, 'stl': stl if os.path.exists(stl) else None})
            shapes.append(shape)
        except Exception as error:
            warnings.append(name + ': ' + str(error))
            traceback.print_exc()
    assembly = None
    if shapes:
        try:
            compound = cq.Compound.makeCompound(shapes)
            assembly = os.path.join(out_dir, 'assembly.step')
            exporters.export(compound, assembly, 'STEP')
        except Exception as error:
            warnings.append('assembly: ' + str(error))
    checks = {}
    if assembly:
        try:
            from OCP.Bnd import Bnd_Box
            from OCP.BRepBndLib import BRepBndLib
            from OCP.BRepCheck import BRepCheck_Analyzer
            from OCP.BRepGProp import BRepGProp
            from OCP.GProp import GProp_GProps
            from OCP.STEPControl import STEPControl_Reader
            reader = STEPControl_Reader()
            reader.ReadFile(assembly)
            reader.TransferRoots()
            shape = reader.OneShape()
            box = Bnd_Box()
            BRepBndLib.Add_s(shape, box)
            xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
            props = GProp_GProps()
            BRepGProp.VolumeProperties_s(shape, props)
            checks = {
                'bbox': {'x': round(xmax - xmin, 3), 'y': round(ymax - ymin, 3), 'z': round(zmax - zmin, 3)},
                'volume': round(float(props.Mass()), 3),
                'valid': bool(BRepCheck_Analyzer(shape).IsValid()),
            }
        except Exception as error:
            warnings.append('geometry checks: ' + str(error))
    emit({'ok': bool(built), 'parts': built, 'assembly': assembly, 'warnings': warnings, 'checks': checks})


if __name__ == '__main__':
    main()
