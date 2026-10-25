"""Type-sensitive JSON identity; validators report differences without fixing data."""


def identity_errors(candidate, accepted, path='$'):
    if type(candidate) is not type(accepted):
        return [path+': immutable value type changed']
    if type(accepted) is dict:
        errors=[path+'.'+key+': immutable field missing' for key in accepted if key not in candidate]
        errors += [path+'.'+key+': unexpected field' for key in candidate if key not in accepted]
        for key in accepted.keys() & candidate.keys():
            errors += identity_errors(candidate[key],accepted[key],path+'.'+key)
        return errors
    if type(accepted) is list:
        if len(candidate)!=len(accepted):return [path+': immutable array length changed']
        return [e for i,(a,b) in enumerate(zip(candidate,accepted))
                for e in identity_errors(a,b,f'{path}[{i}]')]
    return [] if candidate==accepted else [path+': immutable value changed']
